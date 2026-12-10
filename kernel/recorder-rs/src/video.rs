//! The MP4 around the H.264 stream. Frames are timed in screen ticks, so when a tick is missed the previous
//! frame lasts longer and the video still runs at real speed.

use std::fs::File;
use std::io::BufWriter;
use std::path::Path;

use mp4::{AvcConfig, MediaConfig, Mp4Config, Mp4Sample, Mp4Writer, TrackConfig, TrackType};

use crate::h264::Encoder;

const TIMESCALE: u32 = 90_000;
const TRACK: u32 = 1;

struct Pending {
    tick: u64,
    keyframe: bool,
    unit: Vec<u8>,
}

pub struct Video {
    writer: Mp4Writer<BufWriter<File>>,
    ticks_per_second: u32,
    // A sample is written when the next one arrives: only then is its duration known.
    pending: Option<Pending>,
    frames: u64,
}

impl Video {
    /// The file must not exist yet.
    pub fn create(path: &Path, fps: u32, encoder: &Encoder) -> mp4::Result<Video> {
        let file = File::options().write(true).create_new(true).open(path)?;
        let brand = |name: &str| name.parse().expect("a four-letter brand");
        let mut writer = Mp4Writer::write_start(
            BufWriter::new(file),
            &Mp4Config {
                major_brand: brand("isom"),
                minor_version: 512,
                compatible_brands: ["isom", "iso2", "avc1", "mp41"].map(brand).to_vec(),
                timescale: TIMESCALE,
            },
        )?;
        let (width, height) = encoder.size();
        writer.add_track(&TrackConfig {
            track_type: TrackType::Video,
            timescale: TIMESCALE,
            language: "und".to_string(),
            media_conf: MediaConfig::AvcConfig(AvcConfig {
                width: width as u16,
                height: height as u16,
                seq_param_set: encoder.sequence_parameters(),
                pic_param_set: encoder.picture_parameters(),
            }),
        })?;
        Ok(Video { writer, ticks_per_second: fps, pending: None, frames: 0 })
    }

    /// Add the frame seen at ``tick``; ticks must grow.
    pub fn push(&mut self, unit: Vec<u8>, keyframe: bool, tick: u64) -> mp4::Result<()> {
        self.flush(tick)?;
        self.pending = Some(Pending { tick, keyframe, unit });
        Ok(())
    }

    fn time(&self, tick: u64) -> u64 {
        tick * u64::from(TIMESCALE) / u64::from(self.ticks_per_second)
    }

    fn flush(&mut self, until: u64) -> mp4::Result<()> {
        let Some(sample) = self.pending.take() else { return Ok(()) };
        let start = self.time(sample.tick);
        // MP4 puts the length where a bare stream would have a start code.
        let mut bytes = Vec::with_capacity(sample.unit.len() + 4);
        bytes.extend((sample.unit.len() as u32).to_be_bytes());
        bytes.extend(sample.unit);
        self.writer.write_sample(
            TRACK,
            &Mp4Sample {
                start_time: start,
                duration: (self.time(until) - start) as u32,
                rendering_offset: 0,
                is_sync: sample.keyframe,
                bytes: bytes.into(),
            },
        )?;
        self.frames += 1;
        Ok(())
    }

    /// Write the last frame and the index (without it the file does not play); returns the number of frames.
    pub fn finish(mut self) -> mp4::Result<u64> {
        if let Some(last) = self.pending.as_ref().map(|sample| sample.tick) {
            self.flush(last + 1)?;
        }
        self.writer.write_end()?;
        self.writer.into_writer().into_inner().map_err(|e| e.into_error())?.sync_all()?;
        Ok(self.frames)
    }
}
