// The squirrel of the Claude-style skin (frontends/tui/ink/ui/skins/claude-code
// mascot.tsx, heist.ts, winter.ts, idle-thoughts.ts), as the small companion
// in the lower right corner, where the latest Codex keeps its pet. It keeps the
// skin's habits:
//
// - it greets with six frames at two a second and stays on the last one;
// - from December to February it then sits in a plaid blanket with a mug and
//   keeps going (130 ms a frame); KVIST_WINTER=1/0 forces it on or off;
// - on 19 November it wears a bandit mask and holds up a car key, and the
//   header says so with five wanted stars; KVIST_HEIST=1/0 forces it;
// - after two minutes without a key it sits and thinks, and a bubble above it
//   shows a thought, a new one every eight seconds.
//
// Like Codex's pet it is a picture, so it is drawn where the kitty graphics
// protocol's Unicode placeholders work (kitty, Ghostty): the picture is then
// ordinary text cells. KVIST_MASCOT=pictures asks for it anywhere, =off hides it.

use std::io::{self, Write};
use std::sync::OnceLock;
use std::time::Duration;

use chrono::Datelike;
use ratatui::style::{Color, Style};
use ratatui::text::{Line, Span};
use serde_json::Value;

/// The pet's size in cells: four rows, a square picture in cells twice as tall as wide.
pub const ROWS: u16 = 4;
pub const COLUMNS: u16 = 8;
/// Ink's MASCOT_FPS: the greeting plays at two frames a second.
const GREETING_FRAME: Duration = Duration::from_millis(500);
/// Ink's WINTER_FRAME_MS, the pace of the animation the winter frames were taken from.
const WINTER_FRAME: Duration = Duration::from_millis(130);
/// Ink's MASCOT_IDLE_MS: with no key for this long the squirrel sits and thinks.
pub const IDLE_AFTER: Duration = Duration::from_secs(2 * 60);
/// Ink's IDLE_THOUGHT_MS.
const THOUGHT_EVERY: Duration = Duration::from_secs(8);
/// The kitty image ids of the pictures: a fixed prefix and the picture's number,
/// small enough for the 24-bit colour the placeholders carry it in.
const IMAGE_ID_BASE: u32 = 0x4B_56_00;
pub const HEIST_STARS: &str = "★★★★★";
/// The pale cream of Ink's thought bubble.
pub const BUBBLE_COLOR: (u8, u8, u8) = (0xff, 0xe9, 0xcc);

/// The diacritics that number a placeholder's row and column, in the kitty
/// protocol's order (rowcolumn-diacritics.txt).
const DIACRITICS: [char; 8] = ['\u{0305}', '\u{030D}', '\u{030E}', '\u{0310}', '\u{0312}', '\u{033D}', '\u{033E}', '\u{033F}'];

struct Data {
    /// The pictures of this season as base64 PNGs, greeting first, then the winter loop if any.
    pngs: Vec<String>,
    greeting: usize,
    thinking_png: String,
    thoughts: Vec<String>,
}

pub fn heist_day() -> bool {
    match std::env::var("KVIST_HEIST").as_deref() {
        Ok("0") => false,
        Ok("1") => true,
        _ => {
            let today = chrono::Local::now();
            today.month() == 11 && today.day() == 19
        }
    }
}

fn winter() -> bool {
    match std::env::var("KVIST_WINTER").as_deref() {
        Ok("1") => true,
        Ok("0") => false,
        _ => matches!(chrono::Local::now().month(), 12 | 1 | 2),
    }
}

/// Whether the pet is drawn: where the placeholders are known to work (kitty
/// and Ghostty, not through a multiplexer, which does not pass pictures on).
pub fn shown() -> bool {
    match std::env::var("KVIST_MASCOT").as_deref() {
        Ok("off") => return false,
        Ok("pictures") => return true,
        _ => {}
    }
    let term = std::env::var("TERM").unwrap_or_default();
    let multiplexed = std::env::var_os("TMUX").is_some() || term.starts_with("screen") || term.starts_with("tmux");
    let kitty = term == "xterm-kitty" || std::env::var_os("KITTY_WINDOW_ID").is_some();
    let ghostty = term == "xterm-ghostty" || std::env::var("TERM_PROGRAM").is_ok_and(|p| p.eq_ignore_ascii_case("ghostty"));
    (kitty || ghostty) && !multiplexed
}

fn data() -> &'static Data {
    static DATA: OnceLock<Data> = OnceLock::new();
    DATA.get_or_init(|| load(heist_day(), winter()))
}

fn load(heist: bool, winter: bool) -> Data {
    let all: Value = serde_json::from_str(include_str!(concat!(env!("OUT_DIR"), "/mascot.json")))
        .expect("build.rs writes valid JSON");
    let images = if heist { "mascot-heist-images" } else { "mascot-images" };
    let mut pngs = strings_of(&all[images]["MASCOT_PNGS"]);
    let greeting = pngs.len();
    if winter && !heist {
        pngs.extend(strings_of(&all["mascot-winter-images"]["MASCOT_PNGS"]));
    }
    Data {
        pngs,
        greeting,
        thinking_png: all["mascot-images"]["MASCOT_THINKING_PNG"].as_str().unwrap_or("").to_string(),
        thoughts: strings_of(&all["idle-thoughts"]["IDLE_THOUGHTS"]),
    }
}

fn strings_of(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().filter_map(|v| v.as_str().map(str::to_string)).collect()
}

/// The frame to show `elapsed` after the squirrel appeared, and how long until the next.
pub fn frame_at(elapsed: Duration) -> (usize, Option<Duration>) {
    let data = data();
    frame_in(elapsed, data.greeting, data.pngs.len())
}

fn frame_in(elapsed: Duration, greeting: usize, total: usize) -> (usize, Option<Duration>) {
    let greeting_time = GREETING_FRAME * greeting.saturating_sub(1) as u32;
    if elapsed < greeting_time {
        let index = (elapsed.as_millis() / GREETING_FRAME.as_millis()) as usize;
        let next = GREETING_FRAME * (index as u32 + 1) - elapsed;
        return (index, Some(next));
    }
    let last = greeting.saturating_sub(1);
    let loop_frames = total.saturating_sub(greeting);
    if loop_frames == 0 {
        return (last, None);
    }
    // The winter loop follows the greeting's last frame after one greeting beat.
    let since = elapsed - greeting_time;
    if since < GREETING_FRAME {
        return (last, Some(GREETING_FRAME - since));
    }
    let step = ((since - GREETING_FRAME).as_millis() / WINTER_FRAME.as_millis()) as usize;
    (greeting + step % loop_frames, Some(WINTER_FRAME))
}

/// The thought for `idle_for` of idleness (a new one every eight seconds).
pub fn thought(idle_for: Duration, seed: usize) -> String {
    let thoughts = &data().thoughts;
    if thoughts.is_empty() {
        return String::new();
    }
    let step = (idle_for.saturating_sub(IDLE_AFTER).as_secs() / THOUGHT_EVERY.as_secs()) as usize;
    thoughts[(seed + step) % thoughts.len()].clone()
}

/// Which picture of the squirrel: one of the animation's, or the thinking one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Pose {
    Frame(usize),
    Thinking,
}

fn image_id(pose: Pose) -> u32 {
    match pose {
        Pose::Thinking => IMAGE_ID_BASE,
        Pose::Frame(index) => IMAGE_ID_BASE + 1 + index as u32,
    }
}

/// The placeholders of one picture: every cell names its row and column, and
/// its foreground colour is the picture's id.
pub fn rows(pose: Pose) -> Vec<Line<'static>> {
    let id = image_id(pose);
    let style = Style::default().fg(Color::Rgb((id >> 16) as u8, (id >> 8) as u8, id as u8));
    (0..ROWS as usize)
        .map(|row| {
            let cells: String = (0..COLUMNS as usize)
                .map(|column| format!("\u{10EEEE}{}{}", DIACRITICS[row], DIACRITICS[column]))
                .collect();
            Line::from(Span::styled(cells, style))
        })
        .collect()
}

/// Sends every picture once, with a virtual placement the placeholders show
/// at the pet's size. Before the event reader starts, like the colour probe.
pub fn upload_pictures(out: &mut impl Write) -> io::Result<()> {
    let data = data();
    upload(out, image_id(Pose::Thinking), &data.thinking_png)?;
    for (index, png) in data.pngs.iter().enumerate() {
        upload(out, image_id(Pose::Frame(index)), png)?;
    }
    out.flush()
}

fn upload(out: &mut impl Write, id: u32, png_base64: &str) -> io::Result<()> {
    const CHUNK: usize = 4096;
    let bytes = png_base64.as_bytes();
    let chunks: Vec<&[u8]> = bytes.chunks(CHUNK).collect();
    for (at, chunk) in chunks.iter().enumerate() {
        let more = u8::from(at + 1 < chunks.len());
        let chunk = std::str::from_utf8(chunk).unwrap_or_default();
        if at == 0 {
            write!(out, "\x1b_Ga=t,f=100,t=d,i={id},q=2,m={more};{chunk}\x1b\\")?;
        } else {
            write!(out, "\x1b_Gm={more};{chunk}\x1b\\")?;
        }
    }
    write!(out, "\x1b_Ga=p,U=1,i={id},c={COLUMNS},r={ROWS},q=2\x1b\\")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_greeting_plays_once_and_stays_on_its_last_frame() {
        assert_eq!(frame_in(Duration::ZERO, 6, 6), (0, Some(GREETING_FRAME)));
        assert_eq!(frame_in(Duration::from_millis(1200), 6, 6).0, 2);
        assert_eq!(frame_in(Duration::from_secs(60), 6, 6), (5, None));
    }

    #[test]
    fn winter_loops_its_own_frames_after_the_greeting() {
        let after_greeting = GREETING_FRAME * 5 + GREETING_FRAME;
        assert_eq!(frame_in(after_greeting, 6, 15).0, 6);
        assert_eq!(frame_in(after_greeting + WINTER_FRAME * 9, 6, 15).0, 6, "the loop starts over");
        assert_eq!(frame_in(after_greeting + WINTER_FRAME * 10, 6, 15).0, 7);
    }

    #[test]
    fn the_skins_pictures_reach_this_program() {
        let data = load(false, false);
        assert_eq!((data.pngs.len(), data.greeting), (6, 6));
        assert!(!data.thoughts.is_empty() && !data.thinking_png.is_empty());
        let winter = load(false, true);
        assert_eq!((winter.pngs.len(), winter.greeting), (15, 6));
        assert_eq!(load(true, true).pngs.len(), 6, "the heist day keeps its own squirrel");
    }

    #[test]
    fn a_placeholder_row_names_every_cell_and_the_picture_in_its_colour() {
        let rows = rows(Pose::Frame(2));
        assert_eq!(rows.len(), ROWS as usize);
        let line = &rows[2].spans[0];
        assert_eq!(line.style.fg, Some(Color::Rgb(0x4B, 0x56, 0x03)));
        assert!(line.content.starts_with("\u{10EEEE}\u{030E}\u{0305}\u{10EEEE}\u{030E}\u{030D}"));
        assert_eq!(unicode_width::UnicodeWidthStr::width(line.content.as_ref()), COLUMNS as usize);
    }

    #[test]
    fn an_upload_is_chunked_and_ends_with_its_placement() {
        let mut out = Vec::new();
        upload(&mut out, 7, &"A".repeat(5000)).unwrap();
        let text = String::from_utf8(out).unwrap();
        assert!(text.starts_with("\x1b_Ga=t,f=100,t=d,i=7,q=2,m=1;"));
        assert!(text.contains("\x1b_Gm=0;"));
        assert!(text.ends_with("\x1b_Ga=p,U=1,i=7,c=8,r=4,q=2\x1b\\"));
    }
}
