//! `--hub`: the one program that owns the cores of this person's terminal windows (Unix only).
//!
//! A window used to own its core, so two windows never knew of each other and closing one stopped its work. With
//! `--agents` the gateway asks the hub instead: it opens the session once, shows it in every window that asks for it
//! (`live.rs`), goes on when the windows are gone, and tells a list of agents what every session is doing
//! (`board.rs`). The hub starts with the first window that needs it (`link.rs`) and leaves when nothing is left to own.
//!
//! It listens on a socket in a folder only this person can enter, and refuses a peer of another user: the first line
//! of a connection carries the window's environment, keys included, for the core it starts.

pub mod board;
pub mod link;
pub mod live;

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::Shutdown;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{SyncSender, sync_channel};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use crate::btw::context::text_of;
use crate::json::{self, Object, Value};
use crate::owner;
use crate::start::{self, Start};
use crate::store;

use board::Memory;
use live::{CONTROL, Live, Window, held};

/// Lines a window may be behind before it counts as gone; a long answer is a few thousand.
const QUEUE: usize = 20_000;
const REAP: Duration = Duration::from_secs(2);
/// A session nobody looks at gives its memory back; it is opened again from the disk like any other.
const IDLE_SESSION: Duration = Duration::from_secs(10 * 60);
/// How long the hub itself stays with nothing to own.
const IDLE_HUB: Duration = Duration::from_secs(30);
/// A core that was told to finish gets this long before a new one is started in its session.
const LAST_WORDS: Duration = Duration::from_secs(20);
/// For tests: both idle limits, in seconds.
const IDLE_ENV: &str = "KVIST_HUB_IDLE_SECONDS";

type Key = (PathBuf, String);

/// What a connection asks for in its first line.
pub struct Asked {
    pub start: Start,
    pub workspace: PathBuf,
    /// `None`: a new session.
    pub session: Option<String>,
    pub history: bool,
}

pub struct Hub {
    lives: Mutex<HashMap<Key, Arc<Live>>>,
    /// One session is opened at a time, so two windows asking for the same one never start two cores.
    opening: Mutex<()>,
    ended: Condvar,
    generation: Mutex<u64>,
    moved: Condvar,
    ids: AtomicU64,
    connections: AtomicUsize,
    memory: Memory,
}

impl Hub {
    fn new(memory: Memory) -> Arc<Hub> {
        Arc::new(Hub {
            lives: Mutex::default(),
            opening: Mutex::default(),
            ended: Condvar::new(),
            generation: Mutex::new(0),
            moved: Condvar::new(),
            // 0 is a list of agents, which is no window of a session.
            ids: AtomicU64::new(1),
            connections: AtomicUsize::new(0),
            memory,
        })
    }

    /// Something a list of agents shows is different now.
    pub fn changed(&self) {
        *held(&self.generation) += 1;
        self.moved.notify_all();
    }

    /// Waits for a change after `seen`, at most `limit`; returns the generation now.
    fn wait_change(&self, seen: u64, limit: Duration) -> u64 {
        let generation = held(&self.generation);
        let waited = self.moved.wait_timeout_while(generation, limit, |now| *now == seen);
        *waited.unwrap_or_else(PoisonError::into_inner).0
    }

    pub fn remember_unseen(&self, workspace: &Path, session: &str, unseen: bool) {
        self.memory.mark(workspace, session, unseen);
    }

    fn live(&self, workspace: &Path, session: &str) -> Option<Arc<Live>> {
        held(&self.lives).get(&(workspace.to_path_buf(), session.to_string())).cloned()
    }

    fn all(&self) -> Vec<Arc<Live>> {
        held(&self.lives).values().cloned().collect()
    }

    /// The core moved to another session by itself (a dialog of its own, a folder whose state was set aside).
    pub fn renamed(&self, live: &Arc<Live>, before: &str, now: &str) {
        let mut lives = held(&self.lives);
        let old = (live.workspace.clone(), before.to_string());
        if lives.get(&old).is_some_and(|known| Arc::ptr_eq(known, live)) {
            lives.remove(&old);
        }
        lives.entry((live.workspace.clone(), now.to_string())).or_insert_with(|| Arc::clone(live));
    }

    fn forget(&self, live: &Arc<Live>) {
        held(&self.lives).retain(|_, known| !Arc::ptr_eq(known, live));
        self.ended.notify_all();
        self.changed();
    }

    /// The session's core: the one that runs, or a new one.
    fn open(self: &Arc<Self>, asked: &Asked) -> Result<Arc<Live>, String> {
        let _one_at_a_time = held(&self.opening);
        if let Some(name) = &asked.session {
            if let Some(live) = self.running(&asked.workspace, name)? {
                return Ok(live);
            }
            let known = crate::sessions::read_document(&asked.workspace, name).map_err(|error| error.message().to_string())?;
            if known.is_empty() {
                return Err(format!("Unknown session: {name}"));
            }
        }
        owner::ensure_state_folder(&asked.workspace).map_err(|error| error.message().to_string())?;
        let mut rest = asked.start.rest.clone();
        // A folder this computer did not make: its core first asks the person, and only then has a session.
        let session = if owner::is_owned(&asked.workspace) {
            let name = match &asked.session {
                Some(name) => name.clone(),
                None => store::fresh(&asked.workspace).map_err(|error| error.message().to_string())?,
            };
            rest.extend(["--open-session".to_string(), name.clone()]);
            name
        } else {
            format!("?{}", self.ids.fetch_add(1, Ordering::Relaxed))
        };
        let request = Start { core: asked.start.core.clone(), rest, env: asked.start.env.clone(), cwd: asked.start.cwd.clone() };
        let core = start::start(&request, true).map_err(|error| format!("cannot start the core: {error}"))?;
        let live = Live::new(Arc::clone(self), asked.workspace.clone(), &session, asked.session.is_some(), core.stdin);
        held(&self.lives).insert((asked.workspace.clone(), session), Arc::clone(&live));
        self.memory.used(&asked.workspace);
        if let Some(errors) = core.stderr {
            let live = Arc::clone(&live);
            thread::spawn(move || {
                for line in lines(errors) {
                    live.on_core_error_text(&line);
                }
            });
        }
        let (hub, reading) = (Arc::clone(self), Arc::clone(&live));
        let (stdout, waiter) = (core.stdout, core.waiter);
        thread::spawn(move || {
            for line in lines(stdout) {
                reading.on_core_line(&line);
                if reading.restart_asked() {
                    reading.close_core();
                }
            }
            let code = waiter.wait();
            reading.finish(code);
            hub.forget(&reading);
        });
        self.changed();
        Ok(live)
    }

    /// A session's core that runs and is not about to end; one that ends is waited for.
    fn running(&self, workspace: &Path, session: &str) -> Result<Option<Arc<Live>>, String> {
        let key = (workspace.to_path_buf(), session.to_string());
        let deadline = Instant::now() + LAST_WORDS;
        let mut lives = held(&self.lives);
        loop {
            let Some(live) = lives.get(&key) else { return Ok(None) };
            if !live.ending() {
                return Ok(Some(Arc::clone(live)));
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err("This session is still finishing; try again. / Эта сессия ещё завершается; попробуй снова.".to_string());
            }
            lives = self.ended.wait_timeout(lives, left).unwrap_or_else(PoisonError::into_inner).0;
        }
    }
}

/// Lines of a stream until its end; bytes that are not UTF-8 cost only themselves.
fn lines(stream: impl Read) -> impl Iterator<Item = String> {
    let mut reader = BufReader::new(stream);
    std::iter::from_fn(move || {
        let mut line = Vec::new();
        match reader.read_until(b'\n', &mut line) {
            Ok(0) | Err(_) => None,
            Ok(_) => Some(String::from_utf8_lossy(&line).trim_end_matches(['\r', '\n']).to_string()),
        }
    })
}

/// Reads the first line of a connection; `None` when it is not one of ours.
fn asked(message: &Object) -> Option<Asked> {
    let texts = |key: &str| -> Option<Vec<String>> { message.get(key)?.as_array()?.iter().map(|item| item.as_str().map(str::to_string)).collect() };
    let env = message.get("env")?.as_object()?;
    let env = env.iter().map(|(name, value)| Some((name.clone(), value.as_str()?.to_string()))).collect::<Option<Vec<_>>>()?;
    let core = texts("core").filter(|core| !core.is_empty())?;
    Some(Asked {
        start: Start { core, rest: texts("rest")?, env: Some(env), cwd: Some(PathBuf::from(message.get("cwd")?.as_str()?)) },
        workspace: store::resolve_workspace(message.get("workspace")?.as_str()?).ok()?,
        session: message.get("session").and_then(Value::as_str).map(str::to_string),
        history: message.get("history") != Some(&Value::Bool(false)),
    })
}

/// A connection's writer: a thread of its own, so a window that reads slowly holds nobody up.
fn writer(stream: UnixStream) -> SyncSender<String> {
    let (out, queued) = sync_channel::<String>(QUEUE);
    thread::spawn(move || {
        let mut stream = io::BufWriter::new(stream);
        while let Ok(line) = queued.recv() {
            let mut failed = writeln!(stream, "{line}").is_err();
            // What waits already goes in the same write.
            while let Ok(more) = queued.try_recv() {
                failed = failed || writeln!(stream, "{more}").is_err();
            }
            if failed || stream.flush().is_err() {
                break;
            }
        }
        let _ = stream.get_ref().shutdown(Shutdown::Both);
    });
    out
}

fn serve(hub: &Arc<Hub>, stream: UnixStream) {
    let (Ok(reading), Ok(writing)) = (stream.try_clone(), stream.try_clone()) else { return };
    let mut incoming = lines(reading);
    let Some(Value::Object(first)) = incoming.next().as_deref().and_then(json::parse) else { return };
    let Some(asked) = asked(&first) else { return };
    let out = writer(writing);
    match text_of(&first, "op") {
        "open" => serve_window(hub, &asked, out, incoming),
        "agents" => board::serve(hub, &asked, out, incoming),
        _ => {}
    }
}

fn serve_window(hub: &Arc<Hub>, asked: &Asked, out: SyncSender<String>, incoming: impl Iterator<Item = String>) {
    let live = match hub.open(asked) {
        Ok(live) => live,
        Err(reason) => {
            let _ = out.send(format!("{CONTROL}refused {reason}"));
            return;
        }
    };
    let id = hub.ids.fetch_add(1, Ordering::Relaxed);
    let session = live.session();
    if !session.starts_with('?') {
        let _ = out.send(format!("{CONTROL}session {session}"));
    }
    hub.memory.mark(&live.workspace, &session, false);
    live.join(Window { id, out, preview: None }, asked.history);
    for line in incoming {
        live.take(id, &line);
    }
    live.leave(id);
}

fn idle_limit(usual: Duration) -> Duration {
    std::env::var(IDLE_ENV).ok().and_then(|text| text.parse().ok()).map_or(usual, Duration::from_secs_f64)
}

/// The folder and the lock that make this the only hub; `None` when another one is there.
fn claim(socket: &Path) -> io::Result<Option<File>> {
    let folder = socket.parent().ok_or_else(|| io::Error::other("the socket has no folder"))?;
    if !folder.exists() {
        fs::DirBuilder::new().recursive(true).mode(0o700).create(folder)?;
    }
    if !link::private_folder(folder) {
        return Err(io::Error::other(format!("{} must belong to you and be closed to everyone else", folder.display())));
    }
    let lock = crate::sys::private_options().write(true).create(true).truncate(false).open(socket.with_extension("lock"))?;
    match lock.try_lock() {
        Ok(()) => Ok(Some(lock)),
        Err(fs::TryLockError::WouldBlock) => Ok(None),
        Err(fs::TryLockError::Error(error)) => Err(error),
    }
}

pub fn run(socket: &Path) -> ExitCode {
    let lock = match claim(socket) {
        Ok(Some(lock)) => lock,
        // The other one serves whoever started this one.
        Ok(None) => return ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("kvist hub: {error}");
            return ExitCode::from(1);
        }
    };
    // Only a hub that is gone leaves its socket behind while the lock is free.
    let _ = fs::remove_file(socket);
    let listener = match UnixListener::bind(socket).and_then(|listener| {
        fs::set_permissions(socket, fs::Permissions::from_mode(0o600))?;
        Ok(listener)
    }) {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("kvist hub: {}: {error}", socket.display());
            return ExitCode::from(1);
        }
    };
    let hub = Hub::new(Memory::open());
    {
        let hub = Arc::clone(&hub);
        thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                if !link::peer_is_this_user(&stream) {
                    continue;
                }
                let hub = Arc::clone(&hub);
                hub.connections.fetch_add(1, Ordering::AcqRel);
                thread::spawn(move || {
                    serve(&hub, stream);
                    hub.connections.fetch_sub(1, Ordering::AcqRel);
                });
            }
        });
    }
    reap_until_idle(&hub);
    let _ = fs::remove_file(socket);
    drop(lock);
    ExitCode::SUCCESS
}

/// Ends sessions nobody looks at, and returns once the hub itself has had nothing to own for a while.
fn reap_until_idle(hub: &Arc<Hub>) {
    let (session_limit, hub_limit) = (idle_limit(IDLE_SESSION), idle_limit(IDLE_HUB));
    let mut alone_since: Option<Instant> = None;
    loop {
        thread::sleep(REAP.min(hub_limit / 8));
        for live in hub.all() {
            if !live.ending() && live.idle_for(session_limit) {
                live.close_core();
            }
        }
        if !held(&hub.lives).is_empty() || hub.connections.load(Ordering::Acquire) > 0 {
            alone_since = None;
        } else if alone_since.get_or_insert_with(Instant::now).elapsed() >= hub_limit {
            return;
        }
    }
}
