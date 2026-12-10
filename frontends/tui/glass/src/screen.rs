// The agent's browser as pictures: a thread reads the core's `stream_url` (an
// MJPEG stream of the virtual screen, 30 frames a second by default) and hands
// every new frame to the interface. The core serves it on loopback only; any
// other address is refused (docs/UI_API.md §8f, "Previews").

use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream, ToSocketAddrs};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, TrySendError};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use image::AnimationDecoder;
use image::codecs::gif::GifDecoder;

use crate::backdrop::{self, WebFrame};

const TIMEOUT: Duration = Duration::from_secs(3);

pub struct Feed {
    pub url: String,
    stop: Arc<AtomicBool>,
    pub frames: Receiver<Result<Arc<WebFrame>, String>>,
}

/// Decoding a Full HD JPEG takes longer than a 60 fps frame lasts, so frames are decoded by a few threads in
/// turn; one that arrives while all are busy is dropped (a live screen wants the newest, not every one).
const DECODERS: usize = 3;

impl Feed {
    pub fn start(url: &str) -> Result<Feed, String> {
        let (host, path) = loopback(url)?;
        let stop = Arc::new(AtomicBool::new(false));
        let (sender, frames) = mpsc::channel();
        let (jobs, queue) = mpsc::sync_channel::<(u64, Vec<u8>)>(1);
        let queue = Arc::new(Mutex::new(queue));
        for _ in 0..DECODERS {
            let (queue, sender, stopped) = (Arc::clone(&queue), sender.clone(), Arc::clone(&stop));
            thread::spawn(move || {
                while !stopped.load(Ordering::Relaxed) {
                    let job = queue.lock().ok().and_then(|queue| queue.recv_timeout(Duration::from_millis(200)).ok());
                    let Some((version, jpeg)) = job else { continue };
                    let message = match image::load_from_memory(&jpeg) {
                        Ok(picture) => Ok(Arc::new(backdrop::web_frame(picture.to_rgb8(), version))),
                        Err(error) => Err(format!("the frame is not an image ({error})")),
                    };
                    if sender.send(message).is_err() {
                        return;
                    }
                }
            });
        }
        let stopped = Arc::clone(&stop);
        thread::spawn(move || {
            let mut last: Vec<u8> = Vec::new();
            let mut version = 0;
            let mut stream = match open_stream(&host, &path) {
                Ok(stream) => stream,
                Err(error) => {
                    sender.send(Err(error.to_string())).ok();
                    return;
                }
            };
            while !stopped.load(Ordering::Relaxed) {
                match next_frame(&mut stream) {
                    // A still screen is sent over and over; decoding it again shows nothing new.
                    Ok(jpeg) if jpeg == last => {}
                    Ok(jpeg) => {
                        version += 1;
                        last = jpeg.clone();
                        if let Err(TrySendError::Disconnected(_)) = jobs.try_send((version, jpeg)) {
                            return;
                        }
                    }
                    Err(error) => {
                        sender.send(Err(error.to_string())).ok();
                        return;
                    }
                }
            }
        });
        Ok(Feed { url: url.to_string(), stop, frames })
    }
}

impl Drop for Feed {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
    }
}

/// One picture of a saved image and how long it stays: a still image is one
/// such picture, an animated GIF one per frame.
pub struct Shown {
    pub frame: Arc<WebFrame>,
    pub hold: Duration,
}

/// Frames of one picture take versions `version`, `version + 1`, ...; the
/// caller steps its counter by this much per picture.
pub const VERSIONS_PER_PICTURE: u64 = 1 << 16;
// Browsers show a GIF delay under 20 ms as 100 ms; so does the card, or a careless file would spin.
const MIN_GIF_DELAY: Duration = Duration::from_millis(20);
const SLOW_GIF_DELAY: Duration = Duration::from_millis(100);

/// Decodes a picture the agent saved, off the interface's thread (a blur of
/// a large picture takes a moment), and sends its frames for the card.
pub fn load_image(path: String, version: u64) -> Receiver<Result<Vec<Shown>, String>> {
    let (sender, frames) = mpsc::channel();
    thread::spawn(move || {
        let shown = decode(&path, version).map_err(|error| format!("cannot show {path}: {error}"));
        let _ = sender.send(shown);
    });
    frames
}

fn decode(path: &str, version: u64) -> Result<Vec<Shown>, image::ImageError> {
    let still = |picture: image::DynamicImage| {
        vec![Shown { frame: Arc::new(backdrop::web_frame(picture.to_rgb8(), version)), hold: Duration::ZERO }]
    };
    let is_gif = Path::new(path).extension().is_some_and(|ext| ext.eq_ignore_ascii_case("gif"));
    if !is_gif {
        return image::open(path).map(still);
    }
    let file = BufReader::new(std::fs::File::open(path).map_err(image::ImageError::IoError)?);
    let frames = GifDecoder::new(file)?.into_frames().collect_frames()?;
    if frames.len() < 2 {
        return image::open(path).map(still);
    }
    Ok(frames
        .into_iter()
        .zip(version..)
        .map(|(frame, version)| {
            let (numer, denom) = frame.delay().numer_denom_ms();
            let hold = Duration::from_millis(u64::from(numer / denom.max(1)));
            let hold = if hold < MIN_GIF_DELAY { SLOW_GIF_DELAY } else { hold };
            let picture = image::DynamicImage::ImageRgba8(frame.into_buffer()).to_rgb8();
            Shown { frame: Arc::new(backdrop::web_frame(picture, version)), hold }
        })
        .collect())
}

/// An animated picture playing on the card: which frame shows and when the next is due.
pub struct Playing {
    frames: Vec<Shown>,
    index: usize,
    next_at: Instant,
}

impl Playing {
    /// Starts after `start_at` (the first frame is meant to develop in peace).
    pub fn new(frames: Vec<Shown>, start_at: Instant) -> Playing {
        let next_at = start_at + frames[0].hold;
        Playing { frames, index: 0, next_at }
    }

    /// The frame to show now, when it changed since the last call.
    pub fn advance(&mut self, now: Instant) -> Option<Arc<WebFrame>> {
        if now < self.next_at {
            return None;
        }
        self.index = (self.index + 1) % self.frames.len();
        let shown = &self.frames[self.index];
        // A slow terminal skips frames instead of falling ever further behind.
        let on_beat = self.next_at + shown.hold;
        self.next_at = if on_beat > now { on_beat } else { now + shown.hold };
        Some(Arc::clone(&shown.frame))
    }
}

/// Splits a loopback `http://` URL into "host:port" and the request path.
pub(crate) fn loopback(url: &str) -> Result<(String, String), String> {
    let rest = url.strip_prefix("http://").ok_or_else(|| format!("not an http address: {url}"))?;
    let (host, path) = rest.split_once('/').map_or((rest, "/".to_string()), |(h, p)| (h, format!("/{p}")));
    let name = host.rsplit_once(':').map_or(host, |(name, _)| name);
    if !matches!(name, "127.0.0.1" | "localhost" | "[::1]") {
        return Err(format!("not a loopback address: {url}"));
    }
    Ok((host.to_string(), path))
}

/// Connects and reads the response head; what follows are the stream's parts.
fn open_stream(host: &str, path: &str) -> io::Result<BufReader<TcpStream>> {
    let address: SocketAddr = host
        .to_socket_addrs()?
        .next()
        .ok_or_else(|| io::Error::other(format!("no address for {host}")))?;
    let mut stream = TcpStream::connect_timeout(&address, TIMEOUT)?;
    stream.set_read_timeout(Some(TIMEOUT))?;
    let request = format!("GET {path} HTTP/1.0\r\nHost: {host}\r\nConnection: close\r\n\r\n");
    stream.write_all(request.as_bytes())?;
    let mut reader = BufReader::new(stream);
    let mut status = String::new();
    reader.read_line(&mut status)?;
    if status.split_whitespace().nth(1) != Some("200") {
        return Err(io::Error::other(format!("the preview answered {}", status.trim())));
    }
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line)? == 0 {
            return Err(io::Error::other("an incomplete HTTP response"));
        }
        if line.trim().is_empty() {
            return Ok(reader);
        }
    }
}

/// The JPEG of the next part: lines up to a blank one, then `Content-Length` bytes.
fn next_frame(reader: &mut BufReader<TcpStream>) -> io::Result<Vec<u8>> {
    let mut length = None;
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line)? == 0 {
            return Err(io::Error::other("the preview stream ended"));
        }
        let line = line.trim();
        if line.is_empty() {
            if length.is_some() {
                break;
            }
            continue;
        }
        if let Some((name, value)) = line.split_once(':')
            && name.eq_ignore_ascii_case("content-length")
        {
            length = value.trim().parse::<usize>().ok();
        }
    }
    let mut jpeg = vec![0u8; length.unwrap_or_default()];
    reader.read_exact(&mut jpeg)?;
    Ok(jpeg)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    fn write_gif(path: &Path, delays_ms: &[u32]) {
        use image::codecs::gif::{GifEncoder, Repeat};
        use image::{Delay, Frame, Rgba, RgbaImage};

        let mut encoder = GifEncoder::new(std::fs::File::create(path).unwrap());
        encoder.set_repeat(Repeat::Infinite).unwrap();
        for (index, delay) in delays_ms.iter().enumerate() {
            let picture = RgbaImage::from_pixel(32, 32, Rgba([index as u8 * 80, 0, 0, 255]));
            encoder.encode_frame(Frame::from_parts(picture, 0, 0, Delay::from_numer_denom_ms(*delay, 1))).unwrap();
        }
    }

    #[test]
    fn an_animated_gif_becomes_its_frames_and_a_still_picture_one() {
        let folder = std::env::temp_dir().join(format!("kvist-glass-gif-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let animated = folder.join("ball.gif");
        write_gif(&animated, &[120, 0, 300]);
        let still = folder.join("dot.gif");
        write_gif(&still, &[100]);

        let frames = decode(animated.to_str().unwrap(), 1 << 40).unwrap();
        let holds: Vec<u64> = frames.iter().map(|shown| shown.hold.as_millis() as u64).collect();
        let versions: Vec<u64> = frames.iter().map(|shown| shown.frame.version).collect();
        assert_eq!(holds, vec![120, 100, 300], "a zero delay plays as browsers play it");
        assert_eq!(versions, vec![1 << 40, (1 << 40) + 1, (1 << 40) + 2]);
        assert_eq!(decode(still.to_str().unwrap(), 7).unwrap().len(), 1);
        std::fs::remove_dir_all(&folder).ok();
    }

    #[test]
    fn an_animation_steps_on_its_own_beat_and_loops() {
        let shown = |version, ms| Shown {
            frame: Arc::new(backdrop::web_frame(image::RgbImage::new(4, 4), version)),
            hold: Duration::from_millis(ms),
        };
        let start = Instant::now();
        let mut playing = Playing::new(vec![shown(1, 100), shown(2, 50)], start);

        assert!(playing.advance(start + Duration::from_millis(99)).is_none());
        assert_eq!(playing.advance(start + Duration::from_millis(100)).unwrap().version, 2);
        assert!(playing.advance(start + Duration::from_millis(149)).is_none());
        assert_eq!(playing.advance(start + Duration::from_millis(150)).unwrap().version, 1);
        // Far behind (a stalled terminal): one step, not a burst to catch up.
        let late = start + Duration::from_secs(10);
        assert_eq!(playing.advance(late).unwrap().version, 2);
        assert!(playing.advance(late).is_none());
    }

    #[test]
    fn only_loopback_addresses_are_fetched() {
        assert_eq!(loopback("http://127.0.0.1:4100/frame?t=1"), Ok(("127.0.0.1:4100".into(), "/frame?t=1".into())));
        assert!(loopback("http://localhost:9/").is_ok());
        assert!(loopback("http://example.com:80/frame").is_err());
        assert!(loopback("https://127.0.0.1:1/").is_err());
    }

    /// 120 distinct Full HD frames pushed at 60 a second: the feed must keep up with a live screen and
    /// never hand the interface a frame older than one it already has.
    #[test]
    fn a_sixty_frames_a_second_full_hd_stream_is_decoded_in_time() {
        use std::time::Instant;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            let mut chunk = [0u8; 256];
            while !request.ends_with(b"\r\n\r\n") {
                let read = socket.read(&mut chunk).unwrap();
                request.extend_from_slice(&chunk[..read]);
            }
            socket.write_all(b"HTTP/1.0 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=kvistframe\r\n\r\n").unwrap();
            // Made before the stream starts: encoding Full HD frames here would be the slow part of the test.
            let variants: Vec<Vec<u8>> = (0..8u32)
                .map(|index| {
                    let picture = image::RgbImage::from_fn(1920, 1080, |x, y| image::Rgb([((x + index * 31) % 251) as u8, (y % 241) as u8, ((x ^ y) % 255) as u8]));
                    let mut jpeg = std::io::Cursor::new(Vec::new());
                    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpeg, 90).encode_image(&picture).unwrap();
                    jpeg.into_inner()
                })
                .collect();
            for index in 0..120usize {
                let jpeg = &variants[index % variants.len()];
                let head = format!("--kvistframe\r\nContent-Type: image/jpeg\r\nContent-Length: {}\r\n\r\n", jpeg.len());
                if socket.write_all(head.as_bytes()).is_err() || socket.write_all(jpeg).is_err() || socket.write_all(b"\r\n").is_err() {
                    return;
                }
                thread::sleep(Duration::from_millis(16));
            }
        });
        let feed = Feed::start(&format!("http://{address}/stream")).unwrap();
        let (start, mut newest, mut shown) = (Instant::now(), 0, 0);
        while start.elapsed() < Duration::from_millis(2600) {
            if let Ok(Ok(frame)) = feed.frames.recv_timeout(Duration::from_millis(50)) {
                shown += 1;
                newest = newest.max(frame.version);
                assert_eq!(frame.raw.dimensions(), (1920, 1080));
            }
        }
        drop(feed);
        server.join().ok();
        println!("decoded {shown} of 120 frames, newest {newest}");
        assert!(newest >= 100, "the feed fell behind: newest frame {newest}");
        assert!(shown >= 60, "only {shown} frames were decoded");
    }

    #[test]
    fn a_non_200_answer_is_an_error() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let host = listener.local_addr().unwrap().to_string();
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut chunk = [0u8; 256];
            let _read = socket.read(&mut chunk).unwrap();
            socket.write_all(b"HTTP/1.0 403 Forbidden\r\n\r\nno").unwrap();
        });
        assert!(open_stream(&host, "/stream").is_err());
        server.join().unwrap();
    }

    #[test]
    fn frames_are_read_one_part_at_a_time() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let host = listener.local_addr().unwrap().to_string();
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut request = Vec::new();
            let mut chunk = [0u8; 256];
            while !request.ends_with(b"\r\n\r\n") {
                let read = socket.read(&mut chunk).unwrap();
                request.extend_from_slice(&chunk[..read]);
            }
            socket
                .write_all(
                    b"HTTP/1.0 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=kvistframe\r\n\r\n\
                      --kvistframe\r\nContent-Type: image/jpeg\r\nContent-Length: 5\r\n\r\nFRAME\r\n\
                      --kvistframe\r\nContent-Type: image/jpeg\r\nContent-Length: 3\r\n\r\nTWO\r\n",
                )
                .unwrap();
            String::from_utf8_lossy(&request).to_string()
        });
        let mut reader = open_stream(&host, "/stream?token=x").unwrap();
        assert_eq!(next_frame(&mut reader).unwrap(), b"FRAME");
        assert_eq!(next_frame(&mut reader).unwrap(), b"TWO");
        assert!(next_frame(&mut reader).is_err());
        let request = server.join().unwrap();
        assert!(request.starts_with("GET /stream?token=x HTTP/1.0\r\n"));
        assert!(request.contains(&format!("Host: {host}\r\n")));
    }
}
