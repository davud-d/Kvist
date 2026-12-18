//! Own Super+Space and wake a preloaded Dive UI over a private pipe.
use std::{
    env,
    error::Error,
    io::Write,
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

fn main() -> Result<(), Box<dyn Error>> {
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
    let mut args = env::args_os().skip(1);
    let mut child = Command::new(args.next().ok_or("Usage: kvist-dive PYTHON dive.py")?)
        .arg(args.next().ok_or("Missing dive.py")?)
        .arg("--resident")
        .stdin(Stdio::piped())
        .spawn()?;
    let mut pipe = child.stdin.take().expect("piped stdin");
    thread::spawn(move || {
        while let Ok(event) = conn.wait_for_event() {
            match event {
                Event::KeyPress(e) if e.detail == space => {
                    if pipe.write_all(b"t").is_err() {
                        break;
                    }
                }
                _ => {}
            }
        }
    });
    if !child.wait()?.success() {
        return Err("Dive UI exited with an error / Ошибка интерфейса Dive".into());
    }
    Ok(())
}
