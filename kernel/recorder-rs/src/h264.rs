//! A small H.264 Constrained Baseline encoder made for screens.
//!
//! A screen mostly stands still, so a 16x16 block that did not change is sent as "skip" (the decoder keeps what
//! it had) and costs neither time nor bits; a block that did change is coded from its already decoded neighbours
//! (intra 16x16). There is no motion search, so the encoder needs just one picture in memory: its own
//! reconstruction, about 3 MiB at 1920x1080, which is also the reference of the next frame.

use crate::bits::{BitWriter, CHROMA_DC};

const QP: i32 = 23;
// Forward and inverse quantiser scales of QP % 6 = 5, for the three kinds of position in a 4x4 block
// (both coordinates even, both odd, mixed).
const QUANT: [i32; 3] = [7282, 2893, 4559];
const SCALE: [i32; 3] = [18, 29, 23];
const SHIFT: i32 = 15 + QP / 6;
const ROUND: i32 = (1 << SHIFT) / 3;
const ZIGZAG: [usize; 16] = [0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15];
// Where each of a macroblock's 16 luma blocks sits, in the order the stream lists them.
const BLOCK_X: [usize; 16] = [0, 1, 0, 1, 2, 3, 2, 3, 0, 1, 0, 1, 2, 3, 2, 3];
const BLOCK_Y: [usize; 16] = [0, 0, 1, 1, 0, 0, 1, 1, 2, 2, 3, 3, 2, 2, 3, 3];
const _: () = assert!(QP % 6 == 5 && QP < 30, "the tables above are for this QP, and chroma uses it unchanged");

fn kind(index: usize) -> usize {
    match (index % 4 % 2, index / 4 % 2) {
        (0, 0) => 0,
        (1, 1) => 1,
        _ => 2,
    }
}

/// The 4x4 integer transform of H.264.
fn transform(block: &mut [i32; 16]) {
    for (step, stride) in [(1, 4), (4, 1)] {
        for line in 0..4 {
            let at = |i: usize| line * stride + i * step;
            let (a, b, c, d) = (block[at(0)], block[at(1)], block[at(2)], block[at(3)]);
            let (s0, s1, d1, d0) = (a + d, b + c, b - c, a - d);
            block[at(0)] = s0 + s1;
            block[at(1)] = 2 * d0 + d1;
            block[at(2)] = s0 - s1;
            block[at(3)] = d0 - 2 * d1;
        }
    }
}

/// The decoder's inverse transform, rows first, exactly as the standard rounds it.
fn inverse(block: &mut [i32; 16]) {
    for (step, stride) in [(1, 4), (4, 1)] {
        for line in 0..4 {
            let at = |i: usize| line * stride + i * step;
            let (a, b, c, d) = (block[at(0)], block[at(1)], block[at(2)], block[at(3)]);
            let (e0, e1, e2, e3) = (a + c, a - c, (b >> 1) - d, b + (d >> 1));
            block[at(0)] = e0 + e3;
            block[at(1)] = e1 + e2;
            block[at(2)] = e1 - e2;
            block[at(3)] = e0 - e3;
        }
    }
    for value in block {
        *value = (*value + 32) >> 6;
    }
}

fn hadamard4(block: &mut [i32; 16]) {
    for (step, stride) in [(1, 4), (4, 1)] {
        for line in 0..4 {
            let at = |i: usize| line * stride + i * step;
            let (a, b, c, d) = (block[at(0)], block[at(1)], block[at(2)], block[at(3)]);
            block[at(0)] = a + b + c + d;
            block[at(1)] = a + b - c - d;
            block[at(2)] = a - b - c + d;
            block[at(3)] = a - b + c - d;
        }
    }
}

fn hadamard2([a, b, c, d]: [i32; 4]) -> [i32; 4] {
    [a + b + c + d, a - b + c - d, a + b - c - d, a - b - c + d]
}

fn quantise(value: i32, scale: i32, round: i32, shift: i32) -> i32 {
    ((value.abs() * scale + round) >> shift) * value.signum()
}

/// One plane of the reconstructed picture; its sides are whole macroblocks.
struct Plane {
    width: usize,
    pixels: Vec<u8>,
}

impl Plane {
    fn new(width: usize, height: usize) -> Plane {
        Plane { width, pixels: vec![0; width * height] }
    }

    /// The row above and the column left of the N x N block at (x, y), where the picture has them.
    fn neighbours<const N: usize>(&self, x: usize, y: usize) -> (Option<[i32; N]>, Option<[i32; N]>) {
        let get = |at: usize| i32::from(self.pixels[at]);
        let top = (y > 0).then(|| std::array::from_fn(|i| get((y - 1) * self.width + x + i)));
        let left = (x > 0).then(|| std::array::from_fn(|i| get((y + i) * self.width + x - 1)));
        (top, left)
    }
}

/// What one plane of a macroblock turned into: levels per 4x4 block (position 0 unused, it travels in ``dc``).
struct Coded<const BLOCKS: usize> {
    ac: [[i32; 16]; BLOCKS],
    dc: [i32; BLOCKS],
}

impl<const BLOCKS: usize> Coded<BLOCKS> {
    fn has_ac(&self) -> bool {
        self.ac.iter().any(|block| block.iter().any(|&level| level != 0))
    }

    fn scanned(&self, block: usize) -> [i32; 15] {
        std::array::from_fn(|i| self.ac[block][ZIGZAG[i + 1]])
    }
}

/// Transform and quantise the difference between ``source`` and ``prediction``; the DC values come back raw.
fn analyse<const BLOCKS: usize>(source: &[u8], prediction: &[u8], size: usize) -> Coded<BLOCKS> {
    let mut coded = Coded { ac: [[0; 16]; BLOCKS], dc: [0; BLOCKS] };
    let side = size / 4;
    for block in 0..BLOCKS {
        let (bx, by) = (block % side * 4, block / side * 4);
        let mut values: [i32; 16] = std::array::from_fn(|i| {
            let at = (by + i / 4) * size + bx + i % 4;
            i32::from(source[at]) - i32::from(prediction[at])
        });
        transform(&mut values);
        coded.dc[block] = values[0];
        for i in 1..16 {
            coded.ac[block][i] = quantise(values[i], QUANT[kind(i)], ROUND, SHIFT);
        }
    }
    coded
}

/// Rebuild the pixels the decoder will have, from the levels and the dequantised DC values.
fn reconstruct<const BLOCKS: usize>(coded: &Coded<BLOCKS>, dc: &[i32; BLOCKS], prediction: &[u8], plane: &mut Plane,
                                    x: usize, y: usize, size: usize) {
    let side = size / 4;
    for (block, (levels, &dc)) in coded.ac.iter().zip(dc).enumerate() {
        let (bx, by) = (block % side * 4, block / side * 4);
        let mut values: [i32; 16] = std::array::from_fn(|i| (levels[i] * SCALE[kind(i)]) << (QP / 6));
        values[0] = dc;
        inverse(&mut values);
        for (i, value) in values.iter().enumerate() {
            let (px, py) = (bx + i % 4, by + i / 4);
            let pixel = (i32::from(prediction[py * size + px]) + value).clamp(0, 255);
            plane.pixels[(y + py) * plane.width + x + px] = pixel as u8;
        }
    }
}

fn difference(source: &[u8], prediction: &[u8]) -> u32 {
    source.iter().zip(prediction).map(|(&a, &b)| u32::from(a.abs_diff(b))).sum()
}

/// The luma prediction closest to the source, as (mode number, pixels).
fn predict_luma(plane: &Plane, x: usize, y: usize, source: &[u8; 256]) -> (u32, [u8; 256]) {
    let (top, left) = plane.neighbours::<16>(x, y);
    let sum = |edge: &[i32; 16]| edge.iter().sum::<i32>();
    let mean = match (&top, &left) {
        (Some(t), Some(l)) => (sum(t) + sum(l) + 16) >> 5,
        (Some(edge), None) | (None, Some(edge)) => (sum(edge) + 8) >> 4,
        (None, None) => 128,
    };
    let mut best = (2, [mean as u8; 256]);
    let vertical = top.map(|t| (0, std::array::from_fn(|i| t[i % 16] as u8)));
    let horizontal = left.map(|l| (1, std::array::from_fn(|i| l[i / 16] as u8)));
    for candidate in [vertical, horizontal].into_iter().flatten() {
        if difference(source, &candidate.1) < difference(source, &best.1) {
            best = candidate;
        }
    }
    best
}

/// DC prediction of an 8x8 chroma block: each quarter averages the edges next to it.
fn chroma_mean(top: Option<[i32; 8]>, left: Option<[i32; 8]>) -> [u8; 64] {
    let mut out = [128; 64];
    for (qx, qy) in [(0, 0), (1, 0), (0, 1), (1, 1)] {
        let t = top.map(|edge| edge[qx * 4..qx * 4 + 4].iter().sum::<i32>());
        let l = left.map(|edge| edge[qy * 4..qy * 4 + 4].iter().sum::<i32>());
        let mean = match (t, l) {
            (Some(t), Some(l)) if qx == qy => (t + l + 4) >> 3,
            (Some(t), _) if qx > qy => (t + 2) >> 2,
            (_, Some(l)) => (l + 2) >> 2,
            (Some(t), None) => (t + 2) >> 2,
            (None, None) => 128,
        };
        for row in 0..4 {
            let start = (qy * 4 + row) * 8 + qx * 4;
            out[start..start + 4].fill(mean as u8);
        }
    }
    out
}

/// Both chroma planes share one mode: (mode number, prediction of U, prediction of V).
fn predict_chroma(planes: [&Plane; 2], x: usize, y: usize, source: [&[u8; 64]; 2]) -> (u32, [[u8; 64]; 2]) {
    let edges = planes.map(|plane| plane.neighbours::<8>(x, y));
    let mut best = (0, edges.map(|(top, left)| chroma_mean(top, left)));
    let cost = |p: &[[u8; 64]; 2]| difference(source[0], &p[0]) + difference(source[1], &p[1]);
    if edges[0].1.is_some() {
        let across = edges.map(|(_, left)| std::array::from_fn(|i| left.map_or(128, |l| l[i / 8]) as u8));
        if cost(&across) < cost(&best.1) {
            best = (1, across);
        }
    }
    if edges[0].0.is_some() {
        let down = edges.map(|(top, _)| std::array::from_fn(|i| top.map_or(128, |t| t[i % 8]) as u8));
        if cost(&down) < cost(&best.1) {
            best = (2, down);
        }
    }
    best
}

/// How many coefficients each 4x4 block of a plane had; the code of a block depends on its neighbours' counts.
struct Counts {
    width: usize,
    blocks: Vec<u8>,
}

impl Counts {
    fn new(width: usize, height: usize) -> Counts {
        Counts { width, blocks: vec![0; width * height] }
    }

    fn context(&self, x: usize, y: usize) -> i32 {
        let left = (x > 0).then(|| i32::from(self.blocks[y * self.width + x - 1]));
        let top = (y > 0).then(|| i32::from(self.blocks[(y - 1) * self.width + x]));
        match (left, top) {
            (Some(a), Some(b)) => (a + b + 1) >> 1,
            (Some(n), None) | (None, Some(n)) => n,
            (None, None) => 0,
        }
    }

    fn set(&mut self, x: usize, y: usize, value: u8) {
        self.blocks[y * self.width + x] = value;
    }

    fn clear(&mut self, x: usize, y: usize, side: usize) {
        for row in y..y + side {
            self.blocks[row * self.width + x..row * self.width + x + side].fill(0);
        }
    }
}

/// The source pixels of one macroblock, converted to YUV 4:2:0 (BT.709, limited range).
struct Macroblock {
    y: [u8; 256],
    u: [u8; 64],
    v: [u8; 64],
}

impl Macroblock {
    /// ``strip`` is 16 rows of BGRX pixels, ``stride`` bytes each.
    fn convert(strip: &[u8], stride: usize, mb: usize) -> Macroblock {
        let mut out = Macroblock { y: [0; 256], u: [0; 64], v: [0; 64] };
        for cy in 0..8 {
            for cx in 0..8 {
                let mut sum = [0i32; 3];
                for (dx, dy) in [(0, 0), (1, 0), (0, 1), (1, 1)] {
                    let (x, y) = (cx * 2 + dx, cy * 2 + dy);
                    let at = y * stride + (mb * 16 + x) * 4;
                    let (b, g, r) = (i32::from(strip[at]), i32::from(strip[at + 1]), i32::from(strip[at + 2]));
                    out.y[y * 16 + x] = (((47 * r + 157 * g + 16 * b + 128) >> 8) + 16) as u8;
                    sum = [sum[0] + r, sum[1] + g, sum[2] + b];
                }
                let [r, g, b] = sum.map(|total| (total + 2) / 4);
                out.u[cy * 8 + cx] = (((-26 * r - 86 * g + 112 * b + 128) >> 8) + 128) as u8;
                out.v[cy * 8 + cx] = (((112 * r - 102 * g - 10 * b + 128) >> 8) + 128) as u8;
            }
        }
        out
    }
}

/// A fast hash of a macroblock's source pixels: equal means "did not change".
fn fingerprint(strip: &[u8], stride: usize, mb: usize) -> u64 {
    let mut hash = 0x9e37_79b9_7f4a_7c15u64;
    for row in 0..16 {
        let start = row * stride + mb * 64;
        for word in strip[start..start + 64].chunks_exact(8) {
            let word = u64::from_le_bytes(word.try_into().expect("eight bytes"));
            hash = (hash.rotate_left(23) ^ word).wrapping_mul(0x2545_f491_4f6c_dd1d);
        }
    }
    hash
}

pub struct Encoder {
    width: usize,
    height: usize,
    columns: usize,
    rows: usize,
    luma: Plane,
    chroma: [Plane; 2],
    luma_counts: Counts,
    chroma_counts: [Counts; 2],
    seen: Vec<u64>,
    bits: BitWriter,
    // State of the frame being written.
    key: bool,
    row: usize,
    skipped: u32,
    frame_number: u32,
    key_number: u32,
}

impl Encoder {
    /// ``width`` and ``height`` must be even.
    pub fn new(width: usize, height: usize) -> Encoder {
        let (columns, rows) = (width.div_ceil(16), height.div_ceil(16));
        Encoder {
            width,
            height,
            columns,
            rows,
            luma: Plane::new(columns * 16, rows * 16),
            chroma: [Plane::new(columns * 8, rows * 8), Plane::new(columns * 8, rows * 8)],
            luma_counts: Counts::new(columns * 4, rows * 4),
            chroma_counts: [Counts::new(columns * 2, rows * 2), Counts::new(columns * 2, rows * 2)],
            seen: vec![0; columns * rows],
            bits: BitWriter::default(),
            key: false,
            row: 0,
            skipped: 0,
            frame_number: 0,
            key_number: 0,
        }
    }

    pub fn size(&self) -> (usize, usize) {
        (self.width, self.height)
    }

    pub fn rows(&self) -> usize {
        self.rows
    }

    /// Pixels per row of the strips ``row`` takes: the width rounded up to whole macroblocks.
    pub fn padded_width(&self) -> usize {
        self.columns * 16
    }

    pub fn sequence_parameters(&self) -> Vec<u8> {
        let mut b = BitWriter::default();
        b.put(66, 8); // Baseline profile
        b.put(0xc0, 8); // constraint_set0 and 1: Constrained Baseline
        b.put(42, 8); // level 4.2: 1920x1080 at 60 frames a second
        b.ue(0); // seq_parameter_set_id
        b.ue(0); // frame numbers have 4 bits
        b.ue(2); // output order is decoding order
        b.ue(1); // one reference frame
        b.put(0, 1);
        b.ue(self.columns as u32 - 1);
        b.ue(self.rows as u32 - 1);
        b.put(1, 1); // frames only
        b.put(1, 1); // direct_8x8_inference
        b.put(1, 1); // cropping
        b.ue(0);
        b.ue(((self.columns * 16 - self.width) / 2) as u32);
        b.ue(0);
        b.ue(((self.rows * 16 - self.height) / 2) as u32);
        b.put(1, 1); // video usability information:
        b.put(0, 2); // no aspect ratio, no overscan
        b.put(1, 1); // signal type
        b.put(5, 3); // unspecified format
        b.put(0, 1); // limited range
        b.put(1, 1); // colour description: BT.709 three times
        b.put(0x01_01_01, 24);
        b.put(0, 6); // no chroma location, timing, HRD, picture structure or restrictions
        b.nal(0x67)
    }

    pub fn picture_parameters(&self) -> Vec<u8> {
        let mut b = BitWriter::default();
        b.ue(0); // pic_parameter_set_id
        b.ue(0); // seq_parameter_set_id
        b.put(0, 2); // CAVLC, no field order
        b.ue(0); // one slice group
        b.ue(0); // one reference in list 0
        b.ue(0); // and in list 1
        b.put(0, 3); // no weighted prediction
        b.se(QP - 26);
        b.se(0);
        b.se(0); // chroma QP offset
        b.put(1, 1); // the slice header controls the deblocking filter
        b.put(0, 2); // unconstrained intra, no redundant pictures
        b.nal(0x68)
    }

    /// Start a frame. A key frame codes every block, so a player can start there.
    pub fn begin(&mut self, key: bool) {
        (self.key, self.row, self.skipped) = (key, 0, 0);
        if key {
            self.frame_number = 0;
        }
        let b = &mut self.bits;
        b.ue(0); // first macroblock
        b.ue(if key { 7 } else { 5 }); // I or P, the whole picture
        b.ue(0); // pic_parameter_set_id
        b.put(self.frame_number, 4);
        if key {
            b.ue(self.key_number);
            self.key_number = (self.key_number + 1) % 2;
            b.put(0, 2); // reference marking of a key frame
        } else {
            b.put(0, 3); // default reference count, order and marking
        }
        b.se(0); // slice QP delta
        b.ue(1); // no deblocking filter
    }

    /// Code the next row of macroblocks from 16 rows of BGRX pixels, ``padded_width`` wide.
    pub fn row(&mut self, strip: &[u8]) {
        let stride = self.columns * 64;
        for column in 0..self.columns {
            let index = self.row * self.columns + column;
            let hash = fingerprint(strip, stride, column);
            if !self.key && hash == self.seen[index] {
                self.skip(column);
                continue;
            }
            self.seen[index] = hash;
            self.code(column, &Macroblock::convert(strip, stride, column));
        }
        self.row += 1;
    }

    /// Finish the frame as a NAL unit; rows that were not given stay as they were.
    pub fn end(&mut self) -> Vec<u8> {
        while self.row < self.rows {
            for column in 0..self.columns {
                self.skip(column);
            }
            self.row += 1;
        }
        if self.skipped > 0 {
            self.bits.ue(self.skipped);
        }
        self.frame_number = (self.frame_number + 1) % 16;
        self.bits.nal(if self.key { 0x65 } else { 0x41 })
    }

    fn skip(&mut self, column: usize) {
        self.skipped += 1;
        self.luma_counts.clear(column * 4, self.row * 4, 4);
        for counts in &mut self.chroma_counts {
            counts.clear(column * 2, self.row * 2, 2);
        }
    }

    fn code(&mut self, column: usize, source: &Macroblock) {
        let (x, y) = (column * 16, self.row * 16);

        let (luma_mode, prediction) = predict_luma(&self.luma, x, y, &source.y);
        let mut luma = analyse::<16>(&source.y, &prediction, 16);
        let mut dc = luma.dc;
        hadamard4(&mut dc);
        luma.dc = dc.map(|v| quantise(v >> 1, QUANT[0], 2 * ROUND, SHIFT + 1));
        let mut restored = luma.dc;
        hadamard4(&mut restored);
        let restored = restored.map(|v| (v * (16 * SCALE[0]) + (1 << (5 - QP / 6))) >> (6 - QP / 6));
        reconstruct(&luma, &restored, &prediction, &mut self.luma, x, y, 16);

        let [u, v] = &self.chroma;
        let (chroma_mode, predictions) = predict_chroma([u, v], x / 2, y / 2, [&source.u, &source.v]);
        let chroma: [Coded<4>; 2] = std::array::from_fn(|plane| {
            let pixels = if plane == 0 { &source.u } else { &source.v };
            let mut coded = analyse::<4>(pixels, &predictions[plane], 8);
            coded.dc = hadamard2(coded.dc).map(|v| quantise(v, QUANT[0], 2 * ROUND, SHIFT + 1));
            let restored = hadamard2(coded.dc).map(|v| ((v * (16 * SCALE[0])) << (QP / 6)) >> 5);
            reconstruct(&coded, &restored, &predictions[plane], &mut self.chroma[plane], x / 2, y / 2, 8);
            coded
        });

        let luma_ac = luma.has_ac();
        let chroma_kind = if chroma.iter().any(Coded::has_ac) {
            2
        } else {
            u32::from(chroma.iter().any(|c| c.dc.iter().any(|&level| level != 0)))
        };

        let b = &mut self.bits;
        if !self.key {
            b.ue(self.skipped);
            self.skipped = 0;
        }
        let intra_type = 1 + luma_mode + 4 * chroma_kind + if luma_ac { 12 } else { 0 };
        b.ue(intra_type + if self.key { 0 } else { 5 });
        b.ue(chroma_mode);
        b.se(0); // QP delta

        let (bx, by) = (column * 4, self.row * 4);
        let scanned: [i32; 16] = std::array::from_fn(|i| luma.dc[ZIGZAG[i]]);
        b.residual(&scanned, self.luma_counts.context(bx, by));
        for block in 0..16 {
            let (px, py) = (bx + BLOCK_X[block], by + BLOCK_Y[block]);
            let count = if luma_ac {
                let coefficients = luma.scanned(BLOCK_Y[block] * 4 + BLOCK_X[block]);
                b.residual(&coefficients, self.luma_counts.context(px, py))
            } else {
                0
            };
            self.luma_counts.set(px, py, count);
        }
        if chroma_kind > 0 {
            for plane in &chroma {
                b.residual(&plane.dc, CHROMA_DC);
            }
        }
        for (plane, counts) in chroma.iter().zip(&mut self.chroma_counts) {
            for block in 0..4 {
                let (px, py) = (column * 2 + block % 2, self.row * 2 + block / 2);
                let count = if chroma_kind == 2 {
                    b.residual(&plane.scanned(block), counts.context(px, py))
                } else {
                    0
                };
                counts.set(px, py, count);
            }
        }
    }

    /// The picture a decoder shows after the last frame, as planar YUV 4:2:0 cropped to the real size.
    #[cfg(test)]
    pub fn decoded(&self) -> Vec<u8> {
        let mut out = Vec::new();
        for (plane, shrink) in [(&self.luma, 1), (&self.chroma[0], 2), (&self.chroma[1], 2)] {
            for row in 0..self.height / shrink {
                out.extend_from_slice(&plane.pixels[row * plane.width..][..self.width / shrink]);
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Noise, flat colour, gradients and stripes, changing partly from frame to frame.
    fn strip(encoder: &Encoder, frame: u32, row: usize) -> Vec<u8> {
        let width = encoder.padded_width();
        let mut pixels = vec![0; width * 16 * 4];
        for (i, pixel) in pixels.chunks_exact_mut(4).enumerate() {
            let (x, y) = (i % width, row * 16 + i / width);
            let zone = (x / 48 + y / 32) % 5;
            // Zone 0 changes every frame, the others only in one frame out of three.
            let time = if zone == 0 { frame } else { frame / 3 };
            let noise = ((x as u32 * 7919 + y as u32 * 104_729 + time * 31).wrapping_mul(2_654_435_761) >> 24) as u8;
            let value = match zone {
                0 => [noise, noise.rotate_left(3), noise.rotate_left(5)],
                1 => [(x + time as usize * 9) as u8, y as u8, 200],
                2 => [if (x + time as usize).is_multiple_of(3) { 255 } else { 0 }; 3],
                3 => [if noise > 200 { 255 } else { 20 }, 30, 40],
                _ => [(time * 40) as u8, 128, 64],
            };
            pixel[..3].copy_from_slice(&value);
        }
        pixels
    }

    #[test]
    fn a_real_decoder_gets_exactly_the_picture_the_encoder_kept() {
        if std::process::Command::new("ffmpeg").arg("-version").output().is_err() {
            eprintln!("skipped: ffmpeg is not installed");
            return;
        }
        // Sides that are not whole macroblocks, so cropping is checked too.
        let mut encoder = Encoder::new(326, 182);
        let mut stream = Vec::new();
        let mut expected = Vec::new();
        for unit in [encoder.sequence_parameters(), encoder.picture_parameters()] {
            stream.extend([0, 0, 0, 1]);
            stream.extend(unit);
        }
        for frame in 0..40 {
            encoder.begin(frame % 25 == 0);
            for row in 0..encoder.rows() {
                // Some frames stop early: the rows left out must stay as they were.
                if frame % 7 == 3 && row > 4 {
                    break;
                }
                let pixels = strip(&encoder, frame, row);
                encoder.row(&pixels);
            }
            stream.extend([0, 0, 0, 1]);
            stream.extend(encoder.end());
            expected.push(encoder.decoded());
        }
        let base = std::env::temp_dir().join(format!("kvist-rec-{}-conformance", std::process::id()));
        let (input, output) = (base.with_extension("h264"), base.with_extension("yuv"));
        std::fs::write(&input, &stream).unwrap();
        let run = std::process::Command::new("ffmpeg")
            .args(["-v", "error", "-xerror", "-y", "-i"])
            .arg(&input)
            .args(["-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p"])
            .arg(&output)
            .output()
            .unwrap();
        let decoded = std::fs::read(&output).unwrap_or_default();
        std::fs::remove_file(input).unwrap();
        let _ = std::fs::remove_file(output);
        assert!(run.status.success() && run.stderr.is_empty(), "{}", String::from_utf8_lossy(&run.stderr));
        let size = 326 * 182 * 3 / 2;
        assert_eq!(decoded.len(), size * expected.len());
        for (frame, (got, want)) in decoded.chunks(size).zip(&expected).enumerate() {
            assert!(got == want, "frame {frame} differs from the encoder's picture");
        }
    }

    #[test]
    fn a_screen_that_stands_still_costs_a_few_bytes_a_frame() {
        let mut encoder = Encoder::new(1920, 1080);
        let flat = vec![90; encoder.padded_width() * 64];
        for key in [true, false] {
            encoder.begin(key);
            for _ in 0..encoder.rows() {
                encoder.row(&flat);
            }
            let size = encoder.end().len();
            assert!(key || size < 10, "{size}");
        }
    }
}
