//! kvist-rec: records the agent's virtual screen to an MP4 until its standard input closes.
//!
//!     kvist-rec --frames Xvfb_screen0 --cursor cursor.json --out video.mp4 [--fps 60] [--max-seconds 3600]
//!
//! It answers with JSON lines: `{"recording":true,...}` once the first frame is in, and a summary at the end.
//! Closing its input (or writing anything to it) stops it, so a core that dies still leaves a playable file.

mod bits;
mod frame;
mod h264;
mod tables;
mod video;

use std::io::{Read, Write};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use frame::{Cursor, Screen};
use h264::Encoder;
use video::Video;

// A player can only start (or seek to) a key frame; it costs a whole picture, so not too often.
const KEY_SECONDS: u64 = 4;

struct Options {
    frames: PathBuf,
    cursor: Option<PathBuf>,
    out: PathBuf,
    fps: u32,
    max_seconds: u64,
}

fn options(mut args: impl Iterator<Item = String>) -> Result<Options, String> {
    let (mut frames, mut cursor, mut out, mut fps, mut max_seconds) = (None, None, None, 60, 3600);
    while let Some(name) = args.next() {
        let value = args.next().ok_or_else(|| format!("{name} needs a value"))?;
        let number = || value.parse::<u32>().map_err(|_| format!("{name} needs a number"));
        match name.as_str() {
            "--frames" => frames = Some(PathBuf::from(&value)),
            "--cursor" => cursor = Some(PathBuf::from(&value)),
            "--out" => out = Some(PathBuf::from(&value)),
            "--fps" => fps = number()?,
            "--max-seconds" => max_seconds = u64::from(number()?),
            _ => return Err(format!("unknown argument {name}")),
        }
    }
    if !(1..=60).contains(&fps) {
        return Err("--fps must be 1..60".to_string());
    }
    Ok(Options {
        frames: frames.ok_or("--frames is required")?,
        cursor,
        out: out.ok_or("--out is required")?,
        fps,
        max_seconds,
    })
}

fn peak_memory_mib() -> f64 {
    let status = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
    let kib = status
        .lines()
        .find_map(|line| line.strip_prefix("VmHWM:"))
        .and_then(|rest| rest.split_whitespace().next()?.parse::<f64>().ok());
    (kib.unwrap_or(0.0) / 102.4).round() / 10.0
}

fn say(value: serde_json::Value) {
    // The reader may be gone (the core died); the file still has to be finished.
    let _ = writeln!(std::io::stdout(), "{value}");
}

/// Encode what the screen shows now. A screen that cannot be read (it is being restarted) or changed its size
/// is recorded as standing still.
fn grab(options: &Options, encoder: &mut Encoder, strip: &mut [u8], key: bool) -> Vec<u8> {
    let screen = Screen::open(&options.frames).ok().filter(|s| (s.width, s.height) == encoder.size());
    let cursor = options.cursor.as_deref().and_then(Cursor::read);
    let padded = encoder.padded_width();
    encoder.begin(key);
    if let Some(screen) = screen {
        for row in 0..encoder.rows() {
            if screen.strip(row * 16, padded, strip).is_err() {
                break;
            }
            if let Some(cursor) = &cursor {
                cursor.draw(strip, padded, row * 16);
            }
            encoder.row(strip);
        }
    }
    encoder.end()
}

fn record(options: &Options, stop: &AtomicBool) -> Result<(), Box<dyn std::error::Error>> {
    let screen = Screen::open(&options.frames)?;
    let mut encoder = Encoder::new(screen.width, screen.height);
    let mut strip = vec![0; encoder.padded_width() * 16 * 4];
    let (width, height) = encoder.size();
    let mut video = Video::create(&options.out, options.fps, &encoder)?;
    let started = Instant::now();
    video.push(grab(options, &mut encoder, &mut strip, true), true, 0)?;
    say(serde_json::json!({"recording": true, "width": width, "height": height, "fps": options.fps}));

    let fps = u64::from(options.fps);
    let (mut tick, mut key_tick) = (0, 0);
    while !stop.load(Ordering::Relaxed) && tick < options.max_seconds * fps {
        let due = Duration::from_nanos((tick + 1) * 1_000_000_000 / fps);
        std::thread::sleep(due.saturating_sub(started.elapsed()));
        tick = (started.elapsed().as_nanos() * u128::from(fps) / 1_000_000_000).max(u128::from(tick + 1)) as u64;
        let key = tick - key_tick >= KEY_SECONDS * fps;
        if key {
            key_tick = tick;
        }
        video.push(grab(options, &mut encoder, &mut strip, key), key, tick)?;
    }
    let seconds = started.elapsed().as_secs_f64();
    let frames = video.finish()?;
    say(serde_json::json!({
        "done": true,
        "seconds": (seconds * 10.0).round() / 10.0,
        "frames": frames,
        "average_fps": (frames as f64 / seconds.max(0.001) * 10.0).round() / 10.0,
        "bytes": std::fs::metadata(&options.out)?.len(),
        "peak_memory_mib": peak_memory_mib(),
    }));
    Ok(())
}

fn main() {
    let options = match options(std::env::args().skip(1)) {
        Ok(options) => options,
        Err(message) => {
            say(serde_json::json!({"error": message}));
            std::process::exit(2);
        }
    };
    let stop = Arc::new(AtomicBool::new(false));
    let flag = Arc::clone(&stop);
    std::thread::spawn(move || {
        let mut byte = [0u8; 1];
        // Either a byte or end of input means stop; a read error does too.
        let _ = std::io::stdin().read(&mut byte);
        flag.store(true, Ordering::Relaxed);
    });
    if let Err(error) = record(&options, &stop) {
        say(serde_json::json!({"error": error.to_string()}));
        std::process::exit(1);
    }
}
