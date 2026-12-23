// Pictures attached to a request, the way Classic attaches them (frontends/tui/glass/src/attach.rs):
// pasted from the clipboard (Ctrl+V, or a paste that brings no text) or as dropped files' paths,
// on Linux, macOS and Windows alike, named by an `[Image #N]` marker in the input, and sent with
// the goal in the core's `kvist-image-goal` envelope (docs/vision.md). Over the input they show as
// tiles with the picture itself where the terminal draws pictures (kitty, Ghostty), else as small
// labelled squares.

use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use image::imageops::FilterType;
use image::{ImageFormat, RgbaImage};
use serde_json::json;

use crate::clipboard::no_console_window;
use crate::mascot;

pub const MAX_IMAGES: usize = 8;
/// The core refuses larger pictures.
pub const MAX_BYTES: usize = 5 * 1024 * 1024;
/// A clipboard owner that does not answer must not freeze the screen.
const CLIPBOARD_WAIT: Duration = Duration::from_secs(3);
/// A tile's size in cells; its picture is fitted into it (a cell is about twice as tall as wide).
pub const TILE_COLUMNS: u16 = 12;
pub const TILE_ROWS: u16 = 5;
/// Pixels of the tile picture, in the tile's proportions.
const THUMB_WIDTH: u32 = 240;
const THUMB_HEIGHT: u32 = 200;
/// The kitty image ids of the tiles, apart from the squirrel's.
const IMAGE_ID_BASE: u32 = 0x4B_54_00;
/// A list of copied files is short.
const FILE_LIST_LIMIT: usize = 64 * 1024;

/// PowerShell's clipboard picture as base64 PNG, or nothing. Windows PowerShell 5 runs it in a
/// single-threaded apartment (`-STA`), which the clipboard needs.
const WINDOWS_PICTURE: &str = "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; \
    $i = [System.Windows.Forms.Clipboard]::GetImage(); \
    if ($i) { $m = New-Object IO.MemoryStream; $i.Save($m, [System.Drawing.Imaging.ImageFormat]::Png); \
    [Convert]::ToBase64String($m.ToArray()) }";
/// The files copied in Explorer, one path a line.
const WINDOWS_FILES: &str = "Add-Type -AssemblyName System.Windows.Forms; \
    [System.Windows.Forms.Clipboard]::GetFileDropList() | ForEach-Object { $_ }";

#[derive(Clone)]
pub struct Attachment {
    /// The N of its `[Image #N]` marker.
    pub id: u32,
    pub name: String,
    data_url: String,
    /// The tile's picture as a base64 PNG.
    thumb: String,
}

impl Attachment {
    pub fn image_id(&self) -> u32 {
        IMAGE_ID_BASE + self.id
    }

    /// Sends the tile's picture to a terminal that draws pictures, placed at the tile's size.
    pub fn upload(&self, out: &mut impl Write) -> io::Result<()> {
        mascot::upload(out, self.image_id(), &self.thumb, TILE_COLUMNS, TILE_ROWS)?;
        out.flush()
    }

    pub fn forget(&self, out: &mut impl Write) -> io::Result<()> {
        write!(out, "\x1b_Ga=d,d=I,i={},q=2\x1b\\", self.image_id())?;
        out.flush()
    }
}

/// What Ctrl+V finds on the clipboard: pictures (a picture, or picture files copied in a file
/// manager), text, or nothing usable.
pub enum Clipboard {
    Pictures(Vec<Result<Attachment, String>>),
    Text(String),
    Empty,
}

/// Reads the clipboard with what the system has: `wl-paste` / `xclip` / `xsel` on Linux and the
/// BSDs, `osascript` and `pbpaste` on macOS, PowerShell on Windows.
pub fn from_clipboard(first_id: u32) -> Clipboard {
    if let Ok(png) = clipboard_png()
        && !png.is_empty()
    {
        return Clipboard::Pictures(vec![build(first_id, "clipboard.png", "png", png)]);
    }
    if let Some(made) = from_paths(first_id, &clipboard_files()) {
        return Clipboard::Pictures(made);
    }
    match clipboard_text() {
        Some(text) => Clipboard::Text(text),
        None => Clipboard::Empty,
    }
}

/// A paste that names one or more PNG or JPEG files (what a terminal pastes when files are dropped
/// on it): one attachment each, numbered from `first_id`. `None`: it is ordinary text.
pub fn from_paste(first_id: u32, text: &str) -> Option<Vec<Result<Attachment, String>>> {
    let paths: Vec<PathBuf> = dropped_words(text).iter().map(|word| path_in(word)).collect::<Option<_>>()?;
    from_paths(first_id, &paths)
}

/// Attachments for `paths` when every one is a picture file; `None` when any is not.
fn from_paths(first_id: u32, paths: &[PathBuf]) -> Option<Vec<Result<Attachment, String>>> {
    if paths.is_empty() || !paths.iter().all(|path| picture_kind(path).is_some() && path.is_file()) {
        return None;
    }
    let made = paths
        .iter()
        .zip(first_id..)
        .map(|(path, id)| {
            let kind = picture_kind(path).unwrap_or("png");
            let name = path.file_name().map(|name| name.to_string_lossy().into_owned()).unwrap_or_default();
            read_limited(path).and_then(|data| build(id, &name, kind, data))
        })
        .collect();
    Some(made)
}

fn picture_kind(path: &Path) -> Option<&'static str> {
    match path.extension()?.to_str()?.to_ascii_lowercase().as_str() {
        "png" => Some("png"),
        "jpg" | "jpeg" => Some("jpeg"),
        _ => None,
    }
}

/// The ids named by `[Image #N]` markers in `text`, in order, each once.
pub fn markers(text: &str) -> Vec<u32> {
    let mut found = Vec::new();
    let mut rest = text;
    while let Some(at) = rest.find("[Image #") {
        rest = &rest[at + "[Image #".len()..];
        let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
        if !digits.is_empty()
            && rest[digits.len()..].starts_with(']')
            && let Ok(id) = digits.parse()
            && !found.contains(&id)
        {
            found.push(id);
        }
    }
    found
}

/// The byte where a marker ending just before byte `cursor` begins, so one Backspace removes it whole.
pub fn marker_before(text: &str, cursor: usize) -> Option<usize> {
    let before = &text[..cursor];
    if !before.ends_with(']') {
        return None;
    }
    let start = before.rfind("[Image #")?;
    let inside = &before[start..];
    (markers(inside).len() == 1 && inside[1..].find('[').is_none()).then_some(start)
}

/// The goal as the core wants it: plain text, or the envelope with the pictures.
pub fn pack(text: &str, attached: &[&Attachment]) -> String {
    if attached.is_empty() {
        return text.to_string();
    }
    let images: Vec<_> = attached.iter().map(|a| json!({"name": a.name, "data_url": a.data_url})).collect();
    json!({"type": "kvist-image-goal", "text": text, "images": images}).to_string()
}

fn build(id: u32, name: &str, kind: &str, data: Vec<u8>) -> Result<Attachment, String> {
    if data.len() > MAX_BYTES {
        return Err(too_big());
    }
    let decoded = image::load_from_memory(&data).map_err(|error| error.to_string())?;
    Ok(Attachment {
        id,
        name: name.to_string(),
        data_url: format!("data:image/{kind};base64,{}", crate::term::base64(&data)),
        thumb: thumbnail(&decoded.to_rgba8())?,
    })
}

/// The picture fitted into the tile's proportions on a transparent ground, as a base64 PNG.
fn thumbnail(picture: &RgbaImage) -> Result<String, String> {
    let scale = (THUMB_WIDTH as f32 / picture.width().max(1) as f32).min(THUMB_HEIGHT as f32 / picture.height().max(1) as f32);
    let size = |side: u32| ((side as f32 * scale).round() as u32).max(1);
    let small = image::imageops::resize(picture, size(picture.width()), size(picture.height()), FilterType::Triangle);
    let mut tile = RgbaImage::new(THUMB_WIDTH, THUMB_HEIGHT);
    image::imageops::overlay(
        &mut tile,
        &small,
        i64::from((THUMB_WIDTH - small.width()) / 2),
        i64::from((THUMB_HEIGHT - small.height()) / 2),
    );
    let mut png = io::Cursor::new(Vec::new());
    tile.write_to(&mut png, ImageFormat::Png).map_err(|error| error.to_string())?;
    Ok(crate::term::base64(png.get_ref()))
}

fn too_big() -> String {
    if crate::strings::russian() { "Картинка больше 5 МБ" } else { "The picture is over 5 MB" }.to_string()
}

fn read_limited(path: &Path) -> Result<Vec<u8>, String> {
    let file = std::fs::File::open(path).map_err(|error| error.to_string())?;
    let mut data = Vec::new();
    file.take(MAX_BYTES as u64 + 1).read_to_end(&mut data).map_err(|error| error.to_string())?;
    if data.len() > MAX_BYTES {
        return Err(too_big());
    }
    Ok(data)
}

/// The paths in a paste of dropped files. Terminals paste one a line (kitty) or on one line separated
/// by spaces, each quoted ('…' or "…", Windows Terminal) or with its spaces escaped (`a\ b.png`, macOS
/// Terminal and iTerm2). A backslash escapes only off Windows, where it separates folders.
fn dropped_words(text: &str) -> Vec<String> {
    let text = text.trim();
    if text.contains('\n') {
        return text.lines().map(str::trim).filter(|line| !line.is_empty()).map(str::to_string).collect();
    }
    let escapes = !cfg!(windows);
    let mut words = Vec::new();
    let mut word = String::new();
    let mut quote: Option<char> = None;
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        match quote {
            Some(q) if c == q => quote = None,
            Some(_) => word.push(c),
            None if c == '\'' || c == '"' => quote = Some(c),
            None if c == '\\' && escapes => word.extend(chars.next()),
            None if c.is_whitespace() => {
                if !word.is_empty() {
                    words.push(std::mem::take(&mut word));
                }
            }
            None => word.push(c),
        }
    }
    if !word.is_empty() {
        words.push(word);
    }
    words
}

/// One dropped word as a path: maybe still quoted, `file://`-prefixed or relative to the home folder.
fn path_in(word: &str) -> Option<PathBuf> {
    let word = word.trim().trim_matches(|c| c == '\'' || c == '"');
    if word.is_empty() {
        return None;
    }
    let path = match word.strip_prefix("file://") {
        Some(rest) => percent_decoded(rest),
        None => word.to_string(),
    };
    match path.strip_prefix("~/") {
        Some(rest) => Some(home()?.join(rest)),
        None => Some(PathBuf::from(path)),
    }
}

fn home() -> Option<PathBuf> {
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).map(PathBuf::from)
}

fn percent_decoded(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        let hex = bytes.get(i + 1..i + 3).and_then(|pair| std::str::from_utf8(pair).ok()).and_then(|pair| u8::from_str_radix(pair, 16).ok());
        match (bytes[i], hex) {
            (b'%', Some(byte)) => {
                out.push(byte);
                i += 3;
            }
            (byte, _) => {
                out.push(byte);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// The clipboard's picture as PNG bytes; empty or `Err` when it holds none.
fn clipboard_png() -> Result<Vec<u8>, String> {
    if cfg!(target_os = "macos") {
        // AppleScript prints the picture as `«data PNGf89504E47…»`.
        let out = capture("osascript", &["-e", "the clipboard as «class PNGf»"], MAX_BYTES * 2 + 64)?;
        return applescript_data(&String::from_utf8_lossy(&out)).ok_or_else(|| "no picture".to_string());
    }
    if cfg!(windows) {
        let out = capture("powershell", &["-NoProfile", "-STA", "-Command", WINDOWS_PICTURE], MAX_BYTES * 4 / 3 + 64)?;
        return crate::term::base64_decode(String::from_utf8_lossy(&out).trim()).ok_or_else(|| "no picture".to_string());
    }
    read_clipboard(&["--type", "image/png"], &["-t", "image/png", "-o"], None, MAX_BYTES)
}

/// Files copied in the file manager (Finder, Explorer, a Linux file manager); empty when there are none.
fn clipboard_files() -> Vec<PathBuf> {
    let listed = if cfg!(target_os = "macos") {
        capture("osascript", &["-e", "POSIX path of (the clipboard as «class furl»)"], FILE_LIST_LIMIT)
    } else if cfg!(windows) {
        capture("powershell", &["-NoProfile", "-STA", "-Command", WINDOWS_FILES], FILE_LIST_LIMIT)
    } else {
        read_clipboard(&["--type", "text/uri-list"], &["-t", "text/uri-list", "-o"], None, FILE_LIST_LIMIT)
    };
    let Ok(listed) = listed else { return Vec::new() };
    String::from_utf8_lossy(&listed).lines().filter_map(|line| path_in(line.trim())).collect()
}

/// The clipboard's text, for a Ctrl+V that finds no picture.
pub(crate) fn clipboard_text() -> Option<String> {
    let data = if cfg!(target_os = "macos") {
        capture("pbpaste", &[], MAX_BYTES)
    } else if cfg!(windows) {
        capture("powershell", &["-NoProfile", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"], MAX_BYTES)
    } else {
        read_clipboard(&["--no-newline"], &["-o"], Some(&[]), MAX_BYTES)
    }
    .ok()?;
    let text = String::from_utf8(data).ok()?;
    // PowerShell ends what it prints with a line break of its own.
    let text = if cfg!(windows) { text.trim_end_matches(['\r', '\n']).to_string() } else { text };
    (!text.is_empty()).then_some(text)
}

/// The bytes of AppleScript's `«data TYPE<hex>»` (TYPE is four characters).
fn applescript_data(out: &str) -> Option<Vec<u8>> {
    let start = out.find("«data ")? + "«data ".len() + 4;
    let rest = out.get(start..)?;
    let hex = &rest[..rest.find('»')?];
    if !hex.len().is_multiple_of(2) {
        return None;
    }
    (0..hex.len()).step_by(2).map(|i| u8::from_str_radix(hex.get(i..i + 2)?, 16).ok()).collect()
}

/// The clipboards this session has, in the order it would use them: Wayland's `wl-paste` when a
/// compositor is running, then X11's `xclip` and `xsel` — Linux and the BSDs package all three,
/// and a Wayland session under XWayland answers both. `xsel` is left out where a type is asked
/// for, which it cannot choose.
fn clipboard_readers(
    wayland: bool,
    wl: &[&'static str],
    xclip: &[&'static str],
    xsel: Option<&[&'static str]>,
) -> Vec<(&'static str, Vec<&'static str>)> {
    let mut readers = Vec::new();
    if wayland {
        readers.push(("wl-paste", wl.to_vec()));
    }
    let mut args = vec!["-selection", "clipboard"];
    args.extend_from_slice(xclip);
    readers.push(("xclip", args));
    if let Some(extra) = xsel {
        let mut args = vec!["--clipboard", "--output"];
        args.extend_from_slice(extra);
        readers.push(("xsel", args));
    }
    readers
}

/// The first of them that answers, within `CLIPBOARD_WAIT` and `limit` bytes.
fn read_clipboard(
    wl: &[&'static str],
    xclip: &[&'static str],
    xsel: Option<&[&'static str]>,
    limit: usize,
) -> Result<Vec<u8>, String> {
    let wayland = std::env::var_os("WAYLAND_DISPLAY").is_some();
    let mut error = "no clipboard program".to_string();
    for (program, args) in clipboard_readers(wayland, wl, xclip, xsel) {
        match capture(program, &args, limit) {
            Ok(data) => return Ok(data),
            Err(reason) => error = reason,
        }
    }
    Err(error)
}

/// What `program` prints, within `CLIPBOARD_WAIT` and `limit` bytes.
fn capture(program: &str, args: &[&str], limit: usize) -> Result<Vec<u8>, String> {
    let mut command = Command::new(program);
    command.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
    no_console_window(&mut command);
    let mut child = command.spawn().map_err(|error| format!("{program}: {error}"))?;
    let stdout = child.stdout.take().ok_or_else(|| format!("{program}: no output"))?;
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let mut data = Vec::new();
        let read = stdout.take(limit as u64 + 1).read_to_end(&mut data).map(|_| data);
        // The receiver is gone once the wait timed out; nobody needs the data then.
        tx.send(read).ok();
    });
    let data = match rx.recv_timeout(CLIPBOARD_WAIT) {
        Ok(Ok(data)) if data.len() <= limit => data,
        Ok(Ok(_)) => {
            stop(&mut child);
            return Err(too_big());
        }
        Ok(Err(error)) => {
            stop(&mut child);
            return Err(error.to_string());
        }
        Err(_) => {
            stop(&mut child);
            return Err(format!("{program}: no answer"));
        }
    };
    let status = child.wait().map_err(|error| error.to_string())?;
    status.success().then_some(data).ok_or_else(|| format!("{program}: {status}"))
}

fn stop(child: &mut std::process::Child) {
    if let Err(error) = child.kill() {
        eprintln!("kvist-space: could not stop the clipboard program: {error}");
    }
    if let Err(error) = child.wait() {
        eprintln!("kvist-space: could not wait for the clipboard program: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn png_file(name: &str) -> String {
        let path = std::env::temp_dir().join(format!("kvist-space-{}-{name}", std::process::id()));
        RgbaImage::from_pixel(40, 20, image::Rgba([200, 30, 30, 255])).save(&path).expect("a temporary picture");
        path.display().to_string()
    }

    #[test]
    fn markers_are_found_in_order_once_each() {
        assert_eq!(markers("a [Image #2] b [Image #1] [Image #2] [Image #x]"), [2, 1]);
    }

    #[test]
    fn one_backspace_takes_the_whole_marker() {
        let text = "look [Image #3]";
        assert_eq!(marker_before(text, text.len()), Some(5));
        assert_eq!(marker_before("look]", 5), None);
        assert_eq!(marker_before(text, 6), None);
    }

    #[test]
    fn dropped_paths_lose_their_quoting_on_every_system() {
        assert_eq!(path_in("'/tmp/a b.png'"), Some(PathBuf::from("/tmp/a b.png")));
        assert_eq!(path_in("file:///tmp/a%20b.png"), Some(PathBuf::from("/tmp/a b.png")));
        assert_eq!(dropped_words(r"/tmp/a\ b.png"), ["/tmp/a b.png"], "macOS Terminal escapes spaces");
        assert_eq!(dropped_words(r#"'/a b.png' "/c d.jpg""#), ["/a b.png", "/c d.jpg"], "several quoted paths");
        assert_eq!(dropped_words("/a.png\n/b.png\n"), ["/a.png", "/b.png"], "one path a line");
        assert_eq!(dropped_words(r#""C:\Users\me\shot one.png""#), [r"C:\Users\me\shot one.png"], "a quoted Windows path keeps its backslashes");
    }

    #[test]
    fn a_png_file_becomes_an_attachment_the_core_can_read() {
        let made = from_paste(1, &png_file("shot.png")).expect("a picture path");
        let attachment = made.into_iter().next().expect("one").expect("a readable picture");
        assert!(attachment.data_url.starts_with("data:image/png;base64,"));
        assert!(!attachment.thumb.is_empty());
        let goal: serde_json::Value = serde_json::from_str(&pack("see [Image #1]", &[&attachment])).expect("json");
        assert_eq!(goal["type"], "kvist-image-goal");
        assert_eq!(goal["images"][0]["data_url"], serde_json::Value::String(attachment.data_url.clone()));
        assert!(from_paste(2, "just words").is_none());
        assert!(from_paste(2, "/tmp/no-such-picture.png").is_none());
    }

    #[test]
    fn several_dropped_pictures_become_one_attachment_each_and_a_stranger_makes_it_text() {
        let (a, b) = (png_file("one.png"), png_file("two.png"));
        let made = from_paste(4, &format!("'{a}' '{b}'")).expect("two pictures");
        let ids: Vec<u32> = made.iter().map(|m| m.as_ref().expect("readable").id).collect();
        assert_eq!(ids, [4, 5]);
        assert!(from_paste(4, &format!("'{a}' /etc/hostname")).is_none(), "not all pictures: it is text");
    }

    #[test]
    fn the_clipboard_readers_go_from_wayland_to_x11() {
        let names = |wayland| clipboard_readers(wayland, &[], &[], Some(&[])).into_iter().map(|(p, _)| p).collect::<Vec<_>>();
        assert_eq!(names(true), ["wl-paste", "xclip", "xsel"], "XWayland answers both");
        assert_eq!(names(false), ["xclip", "xsel"]);
        let typed = clipboard_readers(false, &[], &["-t", "image/png", "-o"], None);
        assert_eq!(typed, [("xclip", vec!["-selection", "clipboard", "-t", "image/png", "-o"])], "xsel cannot choose a type");
    }

    #[test]
    fn applescript_picture_data_is_read_from_its_hex() {
        assert_eq!(applescript_data("«data PNGf89504E47»\n"), Some(vec![0x89, 0x50, 0x4E, 0x47]));
        assert_eq!(applescript_data("nothing"), None);
        assert_eq!(applescript_data("«data PNGf895»"), None, "half a byte");
    }

    #[test]
    fn a_request_without_pictures_is_sent_as_plain_text() {
        assert_eq!(pack("hello", &[]), "hello");
    }
}
