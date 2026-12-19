use gtk::{
    cairo::{Context, LinearGradient, RectangleInt, Region},
    gdk::{self, prelude::*},
    gdk_pixbuf::{Colorspace, InterpType, Pixbuf},
};
use std::f64::consts::FRAC_PI_2;

#[derive(Clone, Copy, Default)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}
impl Rect {
    pub fn new(x: f64, y: f64, w: f64, h: f64) -> Self {
        Self { x, y, w, h }
    }
    pub fn contains(&self, x: f64, y: f64) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }
    pub fn grow(self, d: f64) -> Self {
        Self::new(self.x - d, self.y - d, self.w + 2. * d, self.h + 2. * d)
    }
    pub fn rounded(self, c: &Context, r: f64) {
        let Self { x, y, w, h } = self;
        let q = FRAC_PI_2;
        c.new_sub_path();
        c.arc(x + w - r, y + r, r, -q, 0.);
        c.arc(x + w - r, y + h - r, r, 0., q);
        c.arc(x + r, y + h - r, r, q, 2. * q);
        c.arc(x + r, y + r, r, 2. * q, 3. * q);
        c.close_path();
    }
    pub fn region(self, r: f64) -> Region {
        let area = Region::create();
        let h = self.h.round() as i32;
        let radius = (r.round() as i32).min(h / 2);
        let w = self.w.round() as i32;
        let x = self.x.round() as i32;
        let y = self.y.round() as i32;
        let strip = |i, dx, height| {
            area.union_rectangle(&RectangleInt::new(x + dx, y + i, w - 2 * dx, height))
                .unwrap();
        };
        strip(radius, 0, h - 2 * radius);
        for i in 0..radius {
            let dx = (r - (r * r - (r - i as f64 - 0.5).powi(2)).sqrt()).round() as i32;
            strip(i, dx, 1);
            strip(h - i - 1, dx, 1);
        }
        area
    }
}

// Only the low frequency colour field survives after opening. Never send this
// surface or its pixels over the controller pipe.
pub fn backdrop(x: i32, y: i32, w: i32, h: i32) -> Option<Pixbuf> {
    let root = gdk::Screen::default()?.root_window()?;
    let src = root.pixbuf(x, y, w, h)?;
    let (sw, sh) = ((w / 7).max(1), (h / 7).max(1));
    let small = src.scale_simple(sw, sh, InterpType::Bilinear)?;
    let bytes = small.read_pixel_bytes();
    let n = small.n_channels() as usize;
    let rgb: Vec<_> = bytes
        .chunks(small.rowstride() as usize)
        .flat_map(|line| line.chunks_exact(n).take(sw as usize))
        .map(|p| [p[0], p[1], p[2]])
        .collect();
    let pixels = frost(rgb, sw as usize, sh as usize);
    Pixbuf::from_mut_slice(pixels, Colorspace::Rgb, false, 8, sw, sh, sw * 3).scale_simple(
        w,
        h,
        InterpType::Bilinear,
    )
}

fn frost(mut rgb: Vec<[u8; 3]>, w: usize, h: usize) -> Vec<u8> {
    // Three box passes approximate a 19 px Gaussian at 1/7 scale.
    let mut tmp = rgb.clone();
    for _ in 0..3 {
        for (i, px) in tmp.iter_mut().enumerate() {
            let x = i % w;
            let y = i / w;
            let mut sum = [0u32; 3];
            let mut count = 0;
            for row in y.saturating_sub(2)..=(y + 2).min(h - 1) {
                for p in &rgb[row * w + x.saturating_sub(2)..=row * w + (x + 2).min(w - 1)] {
                    for k in 0..3 {
                        sum[k] += p[k] as u32;
                    }
                    count += 1;
                }
            }
            for k in 0..3 {
                px[k] = (sum[k] / count) as u8;
            }
        }
        std::mem::swap(&mut tmp, &mut rgb);
    }
    rgb.into_iter()
        .flat_map(|p| {
            let l = 0.21 * p[0] as f64 + 0.72 * p[1] as f64 + 0.07 * p[2] as f64;
            let tone = 27. + l * 0.46 / (1. + l / 285.);
            p.map(|v| (tone + (v as f64 - l) * 0.43).clamp(0., 151.) as u8)
        })
        .collect()
}

pub fn paint(c: &Context, b: Rect, r: f64, bg: Option<&Pixbuf>) {
    if let Some(bg) = bg {
        c.set_source_pixbuf(bg, 0., 0.);
    } else {
        c.set_source_rgb(0.16, 0.16, 0.17);
    }
    c.paint().unwrap();
    c.save().unwrap();
    b.rounded(c, r);
    c.clip();
    let tint = LinearGradient::new(0., b.y, 0., b.y + b.h);
    tint.add_color_stop_rgba(0., 1., 0.99, 0.96, 0.094);
    tint.add_color_stop_rgba(0.15, 1., 0.98, 0.93, 0.046);
    tint.add_color_stop_rgba(1., 0.1, 0.09, 0.09, 0.072);
    c.set_source(&tint).unwrap();
    c.paint().unwrap();
    c.restore().unwrap();
    let rim = LinearGradient::new(0., b.y, 0., b.y + b.h);
    rim.add_color_stop_rgba(0., 1., 1., 1., 0.52);
    rim.add_color_stop_rgba(0.46, 1., 1., 1., 0.18);
    rim.add_color_stop_rgba(0.88, 1., 1., 1., 0.12);
    rim.add_color_stop_rgba(1., 1., 1., 1., 0.25);
    b.grow(-0.5).rounded(c, r - 0.5);
    c.set_source(&rim).unwrap();
    c.set_line_width(1.);
    c.stroke().unwrap();
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn glass_blends_edges_and_keeps_hue_and_contrast() {
        let pixels = (0..40)
            .map(|i| if i < 20 { [255, 0, 0] } else { [0, 0, 255] })
            .collect();
        let out = frost(pixels, 40, 1);
        assert!(out[0] > out[2] + 60 && out[119] > out[117] + 60);
        assert!(out[0] > out[60] && out[60] > out[117]);
        assert!(out[2] < out[62] && out[62] < out[119]);
        assert!(frost(vec![[255; 3]], 1, 1)[0] < 96);
    }

    #[test]
    fn region_matches_panel_bounds_and_clips_corners() {
        let r = Rect::new(24., 26., 640., 64.);
        let area = r.region(32.);
        let ext = RectangleInt::new(0, 0, 0, 0);
        area.extents(&ext);
        assert_eq!(
            (ext.x(), ext.y(), ext.width(), ext.height()),
            (24, 26, 640, 64)
        );
        assert!(!area.contains_point(24, 26));
        assert!(!area.contains_point(663, 89));
        assert!(area.contains_point(344, 58));
    }
}
