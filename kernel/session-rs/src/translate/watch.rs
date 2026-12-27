//! `--translate watch`: says when what the followed agents have has changed.
//!
//! The system reports file changes (inotify, FSEvents, ReadDirectoryChangesW), so waiting costs nothing.
//! The BSDs are looked at every two seconds instead: kqueue wants an open file for each one watched,
//! and a skill can have a thousand. So is a home on a network drive (`KVIST_WATCH=poll`), whose changes
//! no system reports, and one for which the system has no watches left. After a change the program waits for quiet, reads everything again and prints the
//! new state as one line, only if it differs from the last one: `~/.claude.json` is rewritten all the
//! time for reasons that have nothing to do with its servers. It ends when its stdin closes.

use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, RecvTimeoutError, channel};
use std::time::{Duration, Instant};

use notify::{Event, EventHandler, EventKind, PollWatcher, RecursiveMode, Watcher};

use super::{Agent, sources};
use crate::error::{OpError, Result};
use crate::json::Value;

/// An editor or `git pull` writes many files in a row; half of a change must not be installed.
const QUIET: Duration = Duration::from_millis(400);
/// A file that never stops changing is still read this often.
const POLL_EVERY: Duration = Duration::from_secs(2);
const LONGEST_WAIT: Duration = Duration::from_secs(3);

struct Places {
    /// Everything below these folders matters.
    trees: Vec<PathBuf>,
    /// Only these files matter, or these folders coming into being.
    names: Vec<PathBuf>,
    /// The same names as the system may report them: macOS says `/private/var` for `/var`.
    real_names: Vec<PathBuf>,
}

fn watcher(changed: impl EventHandler + Clone) -> notify::Result<Box<dyn Watcher>> {
    let asked = std::env::var("KVIST_WATCH").is_ok_and(|how| how == "poll");
    let bsd = cfg!(any(target_os = "freebsd", target_os = "netbsd", target_os = "openbsd", target_os = "dragonfly"));
    if !asked && !bsd {
        match notify::recommended_watcher(changed.clone()) {
            Ok(watcher) => return Ok(Box::new(watcher)),
            Err(error) => eprintln!("looking every {POLL_EVERY:?} instead: {error}"),
        }
    }
    let often = notify::Config::default().with_poll_interval(POLL_EVERY);
    Ok(Box::new(PollWatcher::new(changed, often)?))
}

pub fn run(agents: &[Agent], home: &Path) -> Result<()> {
    std::thread::spawn(|| {
        // The core holds the other end; when it is gone, so is the reason to watch.
        let _ = std::io::stdin().lock().read_to_end(&mut Vec::new());
        std::process::exit(0);
    });
    let (sender, changes) = channel();
    let broken = |why: String| OpError::Os(format!("files cannot be watched: {why}"));
    let mut watcher = watcher(move |event| drop(sender.send(event))).map_err(|error| broken(error.to_string()))?;
    let mut watched = BTreeMap::new();
    let mut last = String::new();
    loop {
        // Watched before it is read: a change made in between is then seen, not lost.
        let places = places(agents, home);
        watch(watcher.as_mut(), &mut watched, &places);
        let state = Value::Object(sources::scan(agents, home)).to_compact();
        if state != last {
            if writeln!(std::io::stdout(), "{state}").is_err() {
                return Ok(());
            }
            last = state;
        }
        if !wait_for_change(&changes, &places) {
            return Err(broken("the system stopped reporting changes".to_string()));
        }
    }
}

fn places(agents: &[Agent], home: &Path) -> Places {
    let mut places = Places { trees: Vec::new(), names: Vec::new(), real_names: Vec::new() };
    for agent in agents {
        for root in sources::skill_roots(*agent, home).into_iter().chain(sources::command_roots(*agent, home)) {
            places.names.push(root.clone());
            places.trees.extend(std::fs::canonicalize(&root).ok());
        }
        // A skill folder is often a link into another one, which a watch on the root does not follow.
        places.trees.extend(sources::skills(*agent, home).iter().filter(|skill| skill.is_dir()).filter_map(|skill| std::fs::canonicalize(skill).ok()));
        if *agent == Agent::Claude {
            places.names.extend(sources::account_lists(home));
        }
        for file in sources::config_files(*agent, home) {
            // Dotfile managers keep the real file elsewhere.
            places.names.extend(std::fs::canonicalize(&file).ok().filter(|real| *real != file));
            places.names.push(file);
        }
    }
    places.real_names = places.names.iter().filter_map(|name| Some(std::fs::canonicalize(name.parent()?).ok()?.join(name.file_name()?))).collect();
    places.trees.sort();
    // A folder below one already watched needs no watch of its own.
    places.trees.dedup_by(|later, earlier| later.starts_with(earlier));
    places
}

fn watch(watcher: &mut dyn Watcher, watched: &mut BTreeMap<PathBuf, RecursiveMode>, places: &Places) {
    let mut wanted = BTreeMap::new();
    for name in &places.names {
        // A program replaces its settings by a rename, so the folder is watched, not the file; of a
        // folder that is not there yet, the nearest one above it.
        if let Some(folder) = name.ancestors().skip(1).find(|folder| folder.is_dir()) {
            wanted.insert(folder.to_path_buf(), RecursiveMode::NonRecursive);
        }
    }
    for tree in &places.trees {
        wanted.insert(tree.clone(), RecursiveMode::Recursive);
    }
    watched.retain(|path, mode| {
        let keep = wanted.get(path) == Some(mode) && path.is_dir();
        if !keep {
            // It fails for a folder that is gone, which is what was wanted.
            let _ = watcher.unwatch(path);
        }
        keep
    });
    for (path, mode) in wanted {
        if watched.contains_key(&path) {
            continue;
        }
        match watcher.watch(&path, mode) {
            Ok(()) => drop(watched.insert(path, mode)),
            Err(error) => eprintln!("cannot watch {}: {error}", path.display()),
        }
    }
}

/// Block until something that matters changed and then stayed quiet; false when watching broke off.
fn wait_for_change(changes: &Receiver<notify::Result<Event>>, places: &Places) -> bool {
    loop {
        match changes.recv() {
            Ok(event) if matters(&event, places) => break,
            Ok(_) => {}
            Err(_) => return false,
        }
    }
    let started = Instant::now();
    let mut quiet_since = Instant::now();
    while quiet_since.elapsed() < QUIET && started.elapsed() < LONGEST_WAIT {
        match changes.recv_timeout(QUIET.saturating_sub(quiet_since.elapsed())) {
            Ok(event) if matters(&event, places) => quiet_since = Instant::now(),
            Ok(_) => {}
            Err(RecvTimeoutError::Timeout) => break,
            Err(RecvTimeoutError::Disconnected) => return false,
        }
    }
    true
}

fn matters(event: &notify::Result<Event>, places: &Places) -> bool {
    // An error means events were lost: read everything again rather than miss a change.
    let Ok(event) = event else { return true };
    if matches!(event.kind, EventKind::Access(_)) {
        return false;
    }
    event.need_rescan()
        || event.paths.iter().any(|path| {
            places.trees.iter().any(|tree| path.starts_with(tree)) || places.names.iter().chain(&places.real_names).any(|name| name.starts_with(path))
        })
}
