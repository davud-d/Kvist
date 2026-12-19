//! A resident, unmanaged X11 surface. Only the controller speaks to Kvist.
mod editor;
mod glass;
mod panel;
mod scene;
use async_channel::Sender;
use gtk::glib;
use scene::State;
use std::{
    env,
    error::Error,
    io::{BufRead, BufReader},
    process::{Command, Stdio},
    thread,
};
use x11rb::{
    connection::Connection,
    protocol::{
        Event,
        xproto::{ConnectionExt, GrabMode, ModMask},
    },
};

enum Message {
    State(Box<State>),
    Wake,
    Closed,
}

fn shortcut(events: Sender<Message>) -> Result<(), Box<dyn Error>> {
    let (conn, screen) = x11rb::connect(None)?;
    let root = conn.setup().roots[screen].root;
    let first = conn.setup().min_keycode;
    let map = conn
        .get_keyboard_mapping(first, conn.setup().max_keycode - first + 1)?
        .reply()?;
    let space = map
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
    thread::spawn(move || {
        while let Ok(event) = conn.wait_for_event() {
            if matches!(event, Event::KeyPress(e) if e.detail == space)
                && events.send_blocking(Message::Wake).is_err()
            {
                return;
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
    let (tx, rx) = async_channel::bounded(32);
    if args.next().as_deref() != Some("--dive".as_ref()) {
        shortcut(tx.clone())?;
        cmd.arg("--resident");
    }
    let mut child = cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
    let stdout = child.stdout.take().unwrap();
    thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            let Ok(state) = serde_json::from_str(&line) else {
                eprintln!("Invalid Dive state / Ошибка состояния Dive");
                break;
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
