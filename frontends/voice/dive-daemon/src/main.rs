//! A resident, unmanaged X11 surface. Only the controller speaks to Kvist.
mod editor;
mod glass;
mod panel;
mod pill;
mod scene;
use async_channel::Sender;
use gtk::glib;
use scene::State;
use std::{
    collections::HashMap,
    env,
    error::Error,
    io::{BufRead, BufReader},
    process::{self, Command, Stdio},
    thread,
};
use x11rb::{
    connection::Connection,
    protocol::{
        Event,
        xproto::{
            AtomEnum, ChangeWindowAttributesAux, ConnectionExt, EventMask, GrabMode, MapState,
            ModMask,
        },
    },
};

enum Message {
    State(Box<State>),
    Wake,
    Restack(bool),
    Closed,
}

fn is_own_window<C: Connection>(
    conn: &C,
    cache: &mut HashMap<u32, bool>,
    win: u32,
    pid_atom: u32,
    my_pid: u32,
) -> bool {
    if let Some(&own) = cache.get(&win) {
        return own;
    }
    let own = conn
        .get_property(false, win, pid_atom, AtomEnum::CARDINAL, 0, 1)
        .ok()
        .and_then(|cookie| cookie.reply().ok())
        .and_then(|prop| prop.value32()?.next())
        == Some(my_pid);
    if cache.len() > 512 {
        cache.clear();
    }
    cache.insert(win, own);
    own
}

fn needs_restack<C: Connection>(conn: &C, root: u32, own: Option<u32>) -> bool {
    let Some(target) = own else {
        return false;
    };
    let Some(reply) = conn.query_tree(root).ok().and_then(|c| c.reply().ok()) else {
        return true;
    };
    let Some(idx) = reply.children.iter().position(|&w| w == target) else {
        return false;
    };
    reply.children[idx + 1..].iter().any(|&w| {
        conn.get_window_attributes(w)
            .ok()
            .and_then(|c| c.reply().ok())
            .is_some_and(|a| a.map_state == MapState::VIEWABLE)
    })
}

fn watch_x11(events: Sender<Message>, grab_shortcut: bool) -> Result<(), Box<dyn Error>> {
    let (conn, screen) = x11rb::connect(None)?;
    let root = conn.setup().roots[screen].root;
    let mut space = 0u8;
    if grab_shortcut {
        let first = conn.setup().min_keycode;
        let map = conn
            .get_keyboard_mapping(first, conn.setup().max_keycode - first + 1)?
            .reply()?;
        space = map
            .keysyms
            .chunks(map.keysyms_per_keycode as usize)
            .position(|symbols| symbols[0] == 32)
            .ok_or("Space key unavailable / Нет клавиши пробела")? as u8
            + first;
        for locks in [
            ModMask::default(),
            ModMask::LOCK,
            ModMask::M2,
            ModMask::LOCK | ModMask::M2,
        ] {
            conn.grab_key(
                false,
                root,
                ModMask::M4 | locks,
                space,
                GrabMode::ASYNC,
                GrabMode::ASYNC,
            )?
            .check()
            .map_err(|_| "Super+Space already in use / Super+Space уже занято")?;
        }
    }
    let active = conn
        .intern_atom(false, b"_NET_ACTIVE_WINDOW")?
        .reply()?
        .atom;
    let desktop = conn
        .intern_atom(false, b"_NET_CURRENT_DESKTOP")?
        .reply()?
        .atom;
    let stacking = conn
        .intern_atom(false, b"_NET_CLIENT_LIST_STACKING")?
        .reply()?
        .atom;
    let pid_atom = conn.intern_atom(false, b"_NET_WM_PID")?.reply()?.atom;
    let mask = EventMask::SUBSTRUCTURE_NOTIFY | EventMask::PROPERTY_CHANGE;
    let _ = conn.change_window_attributes(root, &ChangeWindowAttributesAux::new().event_mask(mask));
    conn.flush()?;
    let my_pid = process::id();
    thread::spawn(move || {
        let mut cache = HashMap::new();
        let mut dive_xid = None;
        while let Ok(event) = conn.wait_for_event() {
            match event {
                Event::KeyPress(e) if grab_shortcut && e.detail == space => {
                    if events.send_blocking(Message::Wake).is_err() {
                        return;
                    }
                }
                Event::MapNotify(e) => {
                    if is_own_window(&conn, &mut cache, e.window, pid_atom, my_pid) {
                        dive_xid = Some(e.window);
                    } else if needs_restack(&conn, root, dive_xid) {
                        let _ = events.try_send(Message::Restack(true));
                    }
                }
                Event::UnmapNotify(e) if dive_xid == Some(e.window) => {
                    dive_xid = None;
                }
                Event::ConfigureNotify(e) if e.above_sibling != 0 => {
                    if !is_own_window(&conn, &mut cache, e.window, pid_atom, my_pid)
                        && needs_restack(&conn, root, dive_xid)
                    {
                        let _ = events.try_send(Message::Restack(false));
                    }
                }
                Event::DestroyNotify(e) => {
                    cache.remove(&e.window);
                    if dive_xid == Some(e.window) {
                        dive_xid = None;
                    }
                }
                Event::PropertyNotify(e)
                    if e.atom == active || e.atom == desktop || e.atom == stacking =>
                {
                    if needs_restack(&conn, root, dive_xid) {
                        let _ = events.try_send(Message::Restack(true));
                    }
                }
                _ => {}
            }
        }
    });
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = env::args_os().skip(1);
    let mut cmd = Command::new(
        args.next()
            .ok_or("Usage: kvist-dive PYTHON dive.py [--dive]")?,
    );
    cmd.arg(args.next().ok_or("Missing dive.py")?);
    gtk::init()?;
    let (tx, rx) = async_channel::bounded(64);
    let resident = args.next().as_deref() != Some("--dive".as_ref());
    watch_x11(tx.clone(), resident)?;
    if resident {
        cmd.arg("--resident");
    }
    let mut child = cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
    let stdout = child.stdout.take().unwrap();
    thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            let Ok(state) = serde_json::from_str(&line) else {
                // One bad line must not leave a dead surface on the screen.
                eprintln!("Invalid Dive state / Ошибка состояния Dive");
                continue;
            };
            if tx.send_blocking(Message::State(state)).is_err() {
                return;
            }
        }
        let _ = tx.send_blocking(Message::Closed);
    });
    let ui = panel::Panel::new(child.stdin.take().unwrap());
    glib::MainContext::default().spawn_local(async move {
        while let Ok(message) = rx.recv().await {
            match message {
                Message::Wake => ui.toggle(),
                Message::Restack(immediate) => ui.restack(immediate),
                Message::State(state) => ui.update(*state),
                Message::Closed => break,
            }
        }
        gtk::main_quit();
    });
    gtk::main();
    if !child.wait()?.success() {
        return Err("Dive controller exited with an error / Ошибка Dive".into());
    }
    Ok(())
}
