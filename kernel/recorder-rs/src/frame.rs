//! The virtual screen, read from Xvfb's XWD file one strip at a time, with the pointer painted on.
//!
//! Both input files live in a directory the skill's sandbox can write, so every number read from them is checked
//! before it sizes a buffer or indexes one.

use std::fs::File;
use std::io::{self, Read};
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::path::Path;

use base64::Engine as _;

const MAX_SIDE: u32 = 3840;
const MAX_CURSOR_BYTES: u64 = 16 * 1024;
const MAX_CURSOR_SIDE: i64 = 128;

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.to_string())
}

/// The sandbox could swap a file for a link to something of the person's, so links are never followed.
fn open_plain(path: &Path) -> io::Result<File> {
    let file = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err(invalid("not a regular file"));
    }
    Ok(file)
}

/// An open framebuffer of 32-bit BGRX pixels; its sides are cropped to even numbers (4:2:0 needs them).
pub struct Screen {
    file: File,
    start: u64,
    line: u64,
    pub width: usize,
    pub height: usize,
}

impl Screen {
    pub fn open(path: &Path) -> io::Result<Screen> {
        let file = open_plain(path)?;
        let mut header = [0u8; 100];
        file.read_exact_at(&mut header, 0)?;
        let word = |index: usize, big: bool| {
            let bytes: [u8; 4] = header[index * 4..index * 4 + 4].try_into().expect("four bytes");
            if big { u32::from_be_bytes(bytes) } else { u32::from_le_bytes(bytes) }
        };
        let big = match (word(1, true), word(1, false)) {
            (7, _) => true,
            (_, 7) => false,
            _ => return Err(invalid("not an XWD version 7 framebuffer")),
        };
        let (header_size, width, height) = (word(0, big), word(4, big), word(5, big));
        let (byte_order, bits, line, colors) = (word(7, big), word(11, big), word(12, big), word(19, big));
        if !(2..=MAX_SIDE).contains(&width) || !(2..=MAX_SIDE).contains(&height) {
            return Err(invalid("framebuffer size is out of range"));
        }
        if bits != 32 || byte_order != 0 || line < width * 4 || line > MAX_SIDE * 4 {
            return Err(invalid("only 32-bit little-endian framebuffers are supported"));
        }
        if header_size > 4096 || colors > 4096 {
            return Err(invalid("framebuffer header is out of range"));
        }
        Ok(Screen {
            file,
            start: u64::from(header_size) + u64::from(colors) * 12,
            line: u64::from(line),
            width: (width & !1) as usize,
            height: (height & !1) as usize,
        })
    }

    /// Fill ``strip`` with 16 rows starting at ``top``, each ``padded`` pixels wide; past the screen's edge
    /// the last column and row repeat.
    pub fn strip(&self, top: usize, padded: usize, strip: &mut [u8]) -> io::Result<()> {
        let row_bytes = padded * 4;
        let real = self.width * 4;
        for (index, row) in strip.chunks_exact_mut(row_bytes).enumerate() {
            let y = (top + index).min(self.height - 1);
            self.file.read_exact_at(&mut row[..real], self.start + y as u64 * self.line)?;
            let (picture, rest) = row.split_at_mut(real);
            for pixel in rest.chunks_exact_mut(4) {
                pixel.copy_from_slice(&picture[real - 4..]);
            }
        }
        Ok(())
    }
}

/// The pointer as the skill publishes it (Xvfb never paints one into the framebuffer).
pub struct Cursor {
    left: i64,
    top: i64,
    width: i64,
    height: i64,
    /// Premultiplied BGRA.
    pixels: Vec<u8>,
}

impl Cursor {
    /// None when there is no cursor file or it is not what the skill writes: a recording without a pointer is
    /// still a recording.
    pub fn read(path: &Path) -> Option<Cursor> {
        let mut text = Vec::new();
        open_plain(path).ok()?.take(MAX_CURSOR_BYTES + 1).read_to_end(&mut text).ok()?;
        if text.len() as u64 > MAX_CURSOR_BYTES {
            return None;
        }
        Cursor::parse(&text)
    }

    fn parse(text: &[u8]) -> Option<Cursor> {
        let value: serde_json::Value = serde_json::from_slice(text).ok()?;
        let number = |key: &str| value.get(key)?.as_i64().filter(|n| (-10_000..10_000).contains(n));
        let (width, height) = (number("width")?, number("height")?);
        if !(1..=MAX_CURSOR_SIDE).contains(&width) || !(1..=MAX_CURSOR_SIDE).contains(&height) {
            return None;
        }
        let encoded = value.get("pixels")?.as_str()?;
        let pixels = base64::engine::general_purpose::STANDARD.decode(encoded).ok()?;
        if pixels.len() as i64 != width * height * 4 {
            return None;
        }
        let (left, top) = (number("x")? - number("xhot")?, number("y")? - number("yhot")?);
        Some(Cursor { left, top, width, height, pixels })
    }

    /// Paint the part of the pointer that falls into a strip of rows starting at ``top``.
    pub fn draw(&self, strip: &mut [u8], padded: usize, top: usize) {
        let rows = (strip.len() / (padded * 4)) as i64;
        for sy in 0..self.height {
            let y = self.top + sy - top as i64;
            if y < 0 || y >= rows {
                continue;
            }
            for sx in 0..self.width {
                let x = self.left + sx;
                if x < 0 || x >= padded as i64 {
                    continue;
                }
                let source = &self.pixels[((sy * self.width + sx) * 4) as usize..][..4];
                let keep = 255 - u16::from(source[3]);
                let at = (y as usize * padded + x as usize) * 4;
                for (target, &value) in strip[at..at + 3].iter_mut().zip(source) {
                    *target = (u16::from(value) + u16::from(*target) * keep / 255).min(255) as u8;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn framebuffer(width: u32, height: u32, pixel: [u8; 4]) -> Vec<u8> {
        let mut fields = [0u32; 25];
        fields[0] = 100;
        fields[1] = 7;
        fields[4] = width;
        fields[5] = height;
        fields[11] = 32;
        fields[12] = width * 4;
        let mut data: Vec<u8> = fields.iter().flat_map(|f| f.to_be_bytes()).collect();
        data.extend(pixel.repeat((width * height) as usize));
        data
    }

    fn scratch(name: &str, data: &[u8]) -> std::path::PathBuf {
        let path = std::env::temp_dir().join(format!("kvist-rec-{}-{name}", std::process::id()));
        std::fs::write(&path, data).unwrap();
        path
    }

    #[test]
    fn a_strip_repeats_the_edge_past_a_screen_cropped_to_even_sides() {
        let path = scratch("odd", &framebuffer(5, 3, [1, 2, 3, 0]));
        let screen = Screen::open(&path).unwrap();
        let mut strip = vec![0; 16 * 16 * 4];
        screen.strip(0, 16, &mut strip).unwrap();
        std::fs::remove_file(path).unwrap();
        assert_eq!((screen.width, screen.height), (4, 2));
        assert!(strip.chunks(4).all(|pixel| pixel == [1, 2, 3, 0]));
    }

    #[test]
    fn a_header_that_claims_a_huge_screen_is_refused() {
        let mut data = framebuffer(4, 4, [0; 4]);
        data[16..20].copy_from_slice(&1_000_000u32.to_be_bytes());
        let path = scratch("huge", &data);
        let result = Screen::open(&path);
        std::fs::remove_file(path).unwrap();
        assert!(result.is_err());
    }

    #[test]
    fn a_link_in_place_of_the_framebuffer_is_not_followed() {
        let real = scratch("real", &framebuffer(4, 4, [0; 4]));
        let link = real.with_extension("link");
        std::os::unix::fs::symlink(&real, &link).unwrap();
        let result = Screen::open(&link);
        std::fs::remove_file(link).unwrap();
        std::fs::remove_file(real).unwrap();
        assert!(result.is_err());
    }

    #[test]
    fn the_pointer_is_painted_at_its_hot_spot_and_clipped_at_the_edge() {
        let pixels = base64::engine::general_purpose::STANDARD.encode([0u8, 0, 255, 255].repeat(4));
        let json = format!(r#"{{"x":4,"y":17,"xhot":1,"yhot":1,"width":2,"height":2,"pixels":"{pixels}"}}"#);
        let cursor = Cursor::parse(json.as_bytes()).unwrap();
        // The second strip of a 4 pixel wide screen: rows 16 and 17, the pointer's right half hangs off.
        let mut strip = vec![0; 4 * 2 * 4];
        cursor.draw(&mut strip, 4, 16);
        let red: Vec<usize> = strip.chunks(4).enumerate().filter(|(_, p)| p[2] == 255).map(|(i, _)| i).collect();
        assert_eq!(red, [3, 7]);
    }
}
