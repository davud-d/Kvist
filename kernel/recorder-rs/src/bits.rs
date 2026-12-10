//! The bit stream of one NAL unit, and CAVLC residual blocks (ITU-T H.264, 7.3.5.3 and 9.2).

use crate::tables::{COEFF_TOKEN, RUN_BEFORE, TOTAL_ZEROS, TOTAL_ZEROS_CHROMA_DC};

/// nC of a chroma DC block, which has its own code table.
pub const CHROMA_DC: i32 = -1;
/// The largest magnitude the Baseline profile's escape code carries at any suffix length.
const MAX_LEVEL: i32 = 2000;

#[derive(Default)]
pub struct BitWriter {
    bytes: Vec<u8>,
    pending: u64,
    count: u32,
}

impl BitWriter {
    /// Append the low ``length`` bits of ``value`` (at most 32).
    pub fn put(&mut self, value: u32, length: u32) {
        self.pending = (self.pending << length) | (u64::from(value) & ((1u64 << length) - 1));
        self.count += length;
        while self.count >= 8 {
            self.count -= 8;
            self.bytes.push((self.pending >> self.count) as u8);
        }
    }

    /// Unsigned Exp-Golomb.
    pub fn ue(&mut self, value: u32) {
        let code = value + 1;
        let length = 32 - code.leading_zeros();
        self.put(0, length - 1);
        self.put(code, length);
    }

    /// Signed Exp-Golomb.
    pub fn se(&mut self, value: i32) {
        self.ue(if value > 0 { value as u32 * 2 - 1 } else { value.unsigned_abs() * 2 });
    }

    /// Close the payload and wrap it as a NAL unit (without a start code), clearing the writer.
    pub fn nal(&mut self, header: u8) -> Vec<u8> {
        self.put(1, 1);
        if self.count > 0 {
            self.put(0, 8 - self.count);
        }
        let mut unit = Vec::with_capacity(self.bytes.len() + self.bytes.len() / 64 + 1);
        unit.push(header);
        let mut zeros = 0;
        for &byte in &self.bytes {
            // Two zeros followed by a small byte would read as a start code.
            if zeros == 2 && byte <= 3 {
                unit.push(3);
                zeros = 0;
            }
            zeros = if byte == 0 { zeros + 1 } else { 0 };
            unit.push(byte);
        }
        self.bytes.clear();
        unit
    }

    fn code(&mut self, entry: [u8; 2]) {
        self.put(u32::from(entry[0]), u32::from(entry[1]));
    }

    /// One block of quantised coefficients in scan order (16, 15 or 4 of them); returns how many are non-zero.
    pub fn residual(&mut self, coefficients: &[i32], nc: i32) -> u8 {
        let mut levels = [0i32; 16];
        let mut runs = [0usize; 16];
        let (mut total, mut zeros, mut run) = (0, 0, 0);
        // Highest frequency first, which is the order the syntax wants.
        let last = coefficients.iter().rposition(|&c| c != 0);
        if let Some(last) = last {
            for &value in coefficients[..=last].iter().rev() {
                if value == 0 {
                    run += 1;
                    zeros += 1;
                    continue;
                }
                if total > 0 {
                    runs[total - 1] = run;
                }
                run = 0;
                levels[total] = value.clamp(-MAX_LEVEL, MAX_LEVEL);
                total += 1;
            }
        }
        let ones = levels[..total].iter().take(3).take_while(|level| level.abs() == 1).count();
        let class = match nc {
            CHROMA_DC => 4,
            0..=1 => 0,
            2..=3 => 1,
            4..=7 => 2,
            _ => 3,
        };
        self.code(COEFF_TOKEN[class][total][ones]);
        if total == 0 {
            return 0;
        }
        for &level in &levels[..ones] {
            self.put(u32::from(level < 0), 1);
        }
        let mut suffix_length = u32::from(total > 10 && ones < 3);
        for (index, &level) in levels.iter().enumerate().take(total).skip(ones) {
            let mut code = if level > 0 { (level - 1) * 2 } else { -level * 2 - 1 };
            if index == ones && ones < 3 {
                code -= 2;
            }
            self.level(code as u32, suffix_length);
            suffix_length = suffix_length.max(1);
            if level.abs() > 3 << (suffix_length - 1) && suffix_length < 6 {
                suffix_length += 1;
            }
        }
        if total < coefficients.len() {
            let entry = if nc == CHROMA_DC { TOTAL_ZEROS_CHROMA_DC[total][zeros] } else { TOTAL_ZEROS[total][zeros] };
            self.code(entry);
        }
        let mut left = zeros;
        for &run in &runs[..total - 1] {
            if left == 0 {
                break;
            }
            self.code(RUN_BEFORE[left.min(7)][run]);
            left -= run;
        }
        total as u8
    }

    fn level(&mut self, code: u32, suffix_length: u32) {
        let prefix = code >> suffix_length;
        let (prefix, suffix, size) = if suffix_length == 0 && prefix < 14 {
            (prefix, 0, 0)
        } else if suffix_length == 0 && code < 30 {
            (14, code - 14, 4)
        } else if suffix_length > 0 && prefix < 15 {
            (prefix, code & ((1 << suffix_length) - 1), suffix_length)
        } else {
            let base = if suffix_length == 0 { 30 } else { 15 << suffix_length };
            (15, code - base, 12)
        };
        self.put(1, prefix + 1);
        self.put(suffix, size);
    }
}
