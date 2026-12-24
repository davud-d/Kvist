//! `--agents`: the list of every session, live, for a screen that shows them all.
//!
//! One line per change: `{"type": "agents", "agents": [...], "more": [...]}`, the whole list each time (it is a screenful).
//! Sessions with a core come from `Live::row`, the rest from their folders on the disk, so work done in an interface
//! that does not use the hub shows up here too, within a second or two. On the way in: `watch` and `unwatch` (a preview
//! of one session), `send` (a line to a session, as a window of it would send), `pin` (keeps it on top, or not) and
//! `more` (older sessions).

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::SyncSender;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

use crate::btw::context::{object, text_of};
use crate::config;
use crate::json::{self, Object, Value};
use crate::sessions;
use crate::store;
use crate::sys;

use super::live::{Live, Window, address, event_line, held, history_line};
use super::{Asked, Hub};

/// At most this many lists a second: a person reads them, and an agent can take ten steps in that time.
const PACE: Duration = Duration::from_millis(80);
/// How often the disk is looked at for what other interfaces did.
const DISK: Duration = Duration::from_millis(1500);
const PER_WORKSPACE: usize = 15;
const WORKSPACES: usize = 20;
const KEPT: usize = 200;
const PREVIEW_EVENTS: usize = 60;

type Key = (PathBuf, String);

// --- What outlives the hub ------------------------------------------------------

/// The folders worked in lately, the pinned sessions and those whose answer nobody has seen, in `<config>/cache/hub.json`.
pub struct Memory {
    path: Option<PathBuf>,
    kept: Mutex<Kept>,
    disk: Mutex<HashMap<Key, (i128, Option<Object>)>>,
}

#[derive(Default)]
struct Kept {
    /// The latest first.
    workspaces: Vec<PathBuf>,
    unseen: Vec<Key>,
    pinned: Vec<Key>,
}

impl Memory {
    pub fn open() -> Memory {
        let path = config::config_path_and_boundary().ok().and_then(|(file, _)| Some(file.parent()?.join("cache").join("hub.json")));
        let kept = path.as_deref().and_then(read_kept).unwrap_or_default();
        Memory { path, kept: Mutex::new(kept), disk: Mutex::default() }
    }

    pub fn used(&self, workspace: &Path) {
        let mut kept = held(&self.kept);
        if kept.workspaces.first().is_some_and(|first| first == workspace) {
            return;
        }
        kept.workspaces.retain(|known| known != workspace);
        kept.workspaces.insert(0, workspace.to_path_buf());
        kept.workspaces.truncate(WORKSPACES);
        self.write(&kept);
    }

    pub fn mark(&self, workspace: &Path, session: &str, unseen: bool) {
        let mut kept = held(&self.kept);
        if set(&mut kept.unseen, workspace, session, unseen) {
            self.write(&kept);
        }
    }

    fn pin(&self, workspace: &Path, session: &str, pinned: bool) {
        let mut kept = held(&self.kept);
        if set(&mut kept.pinned, workspace, session, pinned) {
            self.write(&kept);
        }
    }

    fn is_pinned(&self, key: &Key) -> bool {
        held(&self.kept).pinned.contains(key)
    }

    fn write(&self, kept: &Kept) {
        let Some(path) = &self.path else { return };
        let folder = |path: &Path| Value::from(path.to_string_lossy().as_ref());
        let keys = |list: &[Key]| list.iter().map(|(workspace, session)| Value::Array(vec![folder(workspace), session.as_str().into()])).collect();
        let document = object([
            ("workspaces", Value::Array(kept.workspaces.iter().map(|path| folder(path)).collect())),
            ("unseen", Value::Array(keys(&kept.unseen))),
            ("pinned", Value::Array(keys(&kept.pinned))),
        ]);
        // A failure only costs a mark in a list.
        let _ = sys::write_private(path, &Value::Object(document).to_compact());
    }

    fn workspaces(&self, first: &Path) -> Vec<PathBuf> {
        let kept = held(&self.kept);
        let others = kept.workspaces.iter().filter(|known| *known != first && known.is_dir());
        std::iter::once(first.to_path_buf()).chain(others.cloned()).collect()
    }

    /// The newest sessions of a folder that have something in them, and whether there are older ones.
    fn on_disk(&self, workspace: &Path, limit: usize, live: &[Key]) -> (Vec<Object>, bool) {
        let mut found: Vec<(i128, String)> = fs::read_dir(workspace.join(".kvist").join("sessions"))
            .into_iter()
            .flatten()
            .flatten()
            .filter_map(|entry| {
                let name = entry.file_name().to_str()?.strip_suffix(".json")?.to_string();
                let info = entry.metadata().ok().filter(|info| info.is_file() && info.len() > 0)?;
                sessions::is_valid_name(&name).then(|| (sys::modified_ns(&info), name))
            })
            .collect();
        found.sort_by(|left, right| right.cmp(left));
        let mut rows = Vec::new();
        let mut older = false;
        for (modified, name) in found {
            let key = (workspace.to_path_buf(), name);
            if live.contains(&key) {
                continue;
            }
            let Some(mut row) = self.stored_row(&key, modified) else { continue };
            // A pinned one is shown however old it is.
            if rows.len() >= limit && !self.is_pinned(&key) {
                older = true;
                if held(&self.kept).pinned.iter().all(|(folder, _)| folder != workspace) {
                    break;
                }
                continue;
            }
            row.set("unseen", held(&self.kept).unseen.contains(&key).into());
            rows.push(row);
        }
        (rows, older)
    }

    fn stored_row(&self, key: &Key, modified: i128) -> Option<Object> {
        if let Some((known, row)) = held(&self.disk).get(key)
            && *known == modified
        {
            return row.clone();
        }
        let row = read_row(key);
        held(&self.disk).insert(key.clone(), (modified, row.clone()));
        row
    }
}

/// Puts a session on a list or takes it off; whether anything changed.
fn set(list: &mut Vec<Key>, workspace: &Path, session: &str, on: bool) -> bool {
    let known = list.iter().position(|(folder, name)| folder == workspace && name == session);
    match (known, on) {
        (None, true) => list.insert(0, (workspace.to_path_buf(), session.to_string())),
        (Some(at), false) => {
            list.remove(at);
        }
        _ => return false,
    }
    list.truncate(KEPT);
    true
}

fn read_kept(path: &Path) -> Option<Kept> {
    let document = json::parse(&fs::read_to_string(path).ok()?)?;
    let document = document.as_object()?;
    let list = |key: &str| document.get(key).and_then(Value::as_array).unwrap_or_default();
    let workspaces = list("workspaces").iter().filter_map(Value::as_str).map(PathBuf::from).collect();
    let keys = |key: &str| {
        let pairs = list(key).iter().filter_map(|pair| match pair.as_array()? {
            [workspace, session] => Some((PathBuf::from(workspace.as_str()?), session.as_str()?.to_string())),
            _ => None,
        });
        pairs.collect()
    };
    Some(Kept { workspaces, unseen: keys("unseen"), pinned: keys("pinned") })
}

/// A session without a core; `None` for one that is empty or belongs to another agent's work.
fn read_row((workspace, session): &Key) -> Option<Object> {
    let document = sessions::read_document(workspace, session).ok()?;
    let said = |key: &str| document.get(key).is_some_and(Value::is_truthy);
    if document.get("service").and_then(Value::as_object).is_some() || !(said("session_history") || said("chat_history") || said("checkpoint") || said("worktree")) {
        return None;
    }
    // What the session works with, as the core keeps it there (kernel/session/model_choice.py).
    let choice = |key: &str| document.get("model_choice").and_then(Value::as_object).and_then(|kept| kept.get(key)).cloned().unwrap_or_default();
    Some(object([
        ("workspace", workspace.to_string_lossy().as_ref().into()),
        ("session", session.as_str().into()),
        ("title", store::text_of(&document, "title").unwrap_or_default().trim().into()),
        ("state", "inactive".into()),
        ("doing", Value::Null),
        ("question", Value::Null),
        ("model", choice("smart")),
        ("effort", choice("effort")),
        ("updated_at", Value::float(document.get("updated_at").and_then(Value::as_float).unwrap_or(0.0))),
        ("unseen", false.into()),
        ("windows", 0usize.into()),
        ("used", true.into()),
        ("worktree", said("worktree").into()),
    ]))
}

// --- The list ---------------------------------------------------------------------

fn list(hub: &Hub, first: &Path, limit: usize, with_disk: bool) -> String {
    let lives = hub.all();
    let mut rows: Vec<Object> = lives.iter().map(|live| live.row()).collect();
    let mut more = Vec::new();
    if with_disk {
        let live: Vec<Key> = lives.iter().map(|live| (live.workspace.clone(), live.session())).collect();
        for workspace in hub.memory.workspaces(first) {
            let (found, older) = hub.memory.on_disk(&workspace, limit, &live);
            rows.extend(found);
            if older {
                more.push(Value::from(workspace.to_string_lossy().as_ref()));
            }
        }
    }
    for row in &mut rows {
        let key = (PathBuf::from(text_of(row, "workspace")), text_of(row, "session").to_string());
        row.set("pinned", hub.memory.is_pinned(&key).into());
    }
    let rows = rows.into_iter().map(Value::Object).collect();
    event_line([("type", "agents".into()), ("agents", Value::Array(rows)), ("more", Value::Array(more))])
}

pub fn serve(hub: &Arc<Hub>, asked: &Asked, out: SyncSender<String>, incoming: impl Iterator<Item = String>) {
    let limit = Arc::new(AtomicUsize::new(PER_WORKSPACE));
    let gone = Arc::new(AtomicBool::new(false));
    {
        let (hub, first, out) = (Arc::clone(hub), asked.workspace.clone(), out.clone());
        let (limit, gone) = (Arc::clone(&limit), Arc::clone(&gone));
        thread::spawn(move || {
            // What runs is known at once; the first look at a cold disk can take a second.
            let mut sent = list(&hub, &first, 0, false);
            if out.send(sent.clone()).is_err() {
                return;
            }
            let mut seen = 0;
            while !gone.load(Ordering::Acquire) {
                let now = list(&hub, &first, limit.load(Ordering::Relaxed), true);
                if now != sent {
                    if out.send(now.clone()).is_err() {
                        return;
                    }
                    sent = now;
                }
                thread::sleep(PACE);
                seen = hub.wait_change(seen, DISK);
            }
        });
    }
    let watching = Watching { hub, asked, out: &out, now: Mutex::new(None), ids: &hub.ids };
    for line in incoming {
        let Some(Value::Object(message)) = json::parse(&line) else { continue };
        if text_of(&message, "op") == "more" {
            limit.fetch_add(PER_WORKSPACE, Ordering::Relaxed);
            hub.changed();
            continue;
        }
        if let Err(reason) = watching.take(&message) {
            let _ = out.send(event_line([("type", "agents_error".into()), ("message", reason.into())]));
        }
    }
    watching.stop();
    gone.store(true, Ordering::Release);
    hub.changed();
}

/// What a list's own window asks about one session.
struct Watching<'a> {
    hub: &'a Arc<Hub>,
    asked: &'a Asked,
    out: &'a SyncSender<String>,
    now: Mutex<Option<(Arc<Live>, u64)>>,
    ids: &'a AtomicU64,
}

impl Watching<'_> {
    fn stop(&self) {
        if let Some((live, id)) = held(&self.now).take() {
            live.leave(id);
        }
    }

    fn take(&self, message: &Object) -> Result<(), String> {
        let op = text_of(message, "op");
        if op == "unwatch" {
            self.stop();
            return Ok(());
        }
        let workspace = store::resolve_workspace(text_of(message, "workspace")).map_err(|error| error.message().to_string())?;
        let session = text_of(message, "session");
        if !sessions::is_valid_name(session) {
            return Err(sessions::invalid_name(session).message().to_string());
        }
        match op {
            "watch" => {
                self.watch(&workspace, session);
                Ok(())
            }
            "pin" => {
                self.hub.memory.pin(&workspace, session, message.get("on").is_some_and(Value::is_true));
                self.hub.changed();
                Ok(())
            }
            "send" => self.send(workspace, session, message.get("message").and_then(Value::as_object)),
            other => Err(format!("Unknown request: {other}")),
        }
    }

    /// The conversation so far, and what goes on in it when it has a core.
    fn watch(&self, workspace: &Path, session: &str) {
        self.stop();
        let address = address(workspace, session);
        let begun = format!("{{\"type\": \"watching\", {address}}}");
        if self.out.send(begun).is_err() {
            return;
        }
        if let Some(live) = self.hub.live(workspace, session) {
            let id = self.ids.fetch_add(1, Ordering::Relaxed);
            live.join(Window { id, out: self.out.clone(), preview: Some(address) }, true);
            *held(&self.now) = Some((live, id));
        } else if let Some(history) = history_line(workspace, session, PREVIEW_EVENTS, None) {
            let _ = self.out.send(format!("{{\"type\": \"watched\", {address}, \"event\": {history}}}"));
        }
    }

    /// A line for a session, as its own window would send it. Only a message starts a core for it.
    fn send(&self, workspace: PathBuf, session: &str, message: Option<&Object>) -> Result<(), String> {
        let message = message.ok_or("send needs a message")?;
        let live = match self.hub.live(&workspace, session).filter(|live| !live.ending()) {
            Some(live) => live,
            None if text_of(message, "type") == "goal" => {
                let start = &self.asked.start;
                self.hub.open(&Asked {
                    start: crate::start::Start {
                        core: start.core.clone(),
                        rest: super::link::in_workspace(&start.rest, &workspace),
                        env: start.env.clone(),
                        cwd: Some(workspace.clone()),
                    },
                    workspace,
                    session: Some(session.to_string()),
                    history: false,
                })?
            }
            None => return Ok(()),
        };
        // The preview that sent it already shows it, as a window does.
        let from = held(&self.now).as_ref().filter(|(watched, _)| Arc::ptr_eq(watched, &live)).map_or(0, |(_, id)| *id);
        live.take(from, &Value::Object(message.clone()).to_compact());
        Ok(())
    }
}
