use crate::glass::Rect;
use base64::{Engine, engine::general_purpose::STANDARD};
use gtk::{
    cairo::{Context, LineCap, LineJoin, LinearGradient},
    gdk::prelude::*,
    gdk_pixbuf::{Pixbuf, PixbufLoader},
    pango::{self, Layout, SCALE},
    prelude::*,
};
use serde::Deserialize;
use std::f64::consts::{PI, TAU};

#[derive(Deserialize, Default, PartialEq, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    #[default]
    Hidden,
    Entry,
    Busy,
    Confirm,
    Question,
    Vision,
    Review,
    Pill,
}

#[derive(Deserialize, Default, PartialEq, Debug, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum Phase {
    #[default]
    Off,
    Connecting,
    Listening,
    Thinking,
    Acting,
    Asking,
}

#[derive(Deserialize)]
pub struct Ask {
    pub id: String,
    pub title: String,
    pub body: String,
    pub yes: String,
    pub no: String,
}

#[derive(Default, Deserialize)]
pub struct State {
    pub mode: Mode,
    pub title: String,
    pub body: String,
    pub thought: String,
    pub steps: Vec<(String, String)>,
    pub mic: String,
    pub busy: bool,
    pub description: String,
    pub live: bool,
    pub pinned: bool,
    pub ru: bool,
    pub desktop: u64,
    pub reset: u64,
    pub release: u64,
    pub generation: u64,
    pub grid: Option<String>,
    pub mark: Option<(f64, f64)>,
    pub request: String,
    #[serde(default)]
    pub session: bool,
    #[serde(default)]
    pub phase: Phase,
    #[serde(default)]
    pub level: f64,
    #[serde(default)]
    pub heard: String,
    #[serde(default)]
    pub hearing: String,
    #[serde(default)]
    pub task: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub note_id: u64,
    #[serde(default)]
    pub ask: Option<Ask>,
}
impl State {
    pub fn tr<'a>(&self, en: &'a str, ru: &'a str) -> &'a str {
        if self.ru { ru } else { en }
    }
    pub fn editing(&self) -> bool {
        matches!(self.mode, Mode::Entry | Mode::Question)
    }
    pub fn deciding(&self) -> bool {
        matches!(self.mode, Mode::Confirm | Mode::Vision | Mode::Review)
    }
    pub fn modal(&self) -> bool {
        !matches!(self.mode, Mode::Hidden | Mode::Pill)
    }
    pub fn sign(&self) -> Sign {
        // Only a live session has phases; the older modes have the busy flag.
        let phase = if self.session { self.phase } else { Phase::Off };
        match phase {
            Phase::Listening => Sign::Voice(self.level.clamp(0., 1.)),
            Phase::Thinking => Sign::Thinking,
            Phase::Acting | Phase::Asking => Sign::Steady,
            Phase::Off if self.busy && !self.session => Sign::Thinking,
            Phase::Off | Phase::Connecting => Sign::Idle,
        }
    }
    pub fn preview(&self) -> Option<Pixbuf> {
        let bytes = STANDARD.decode(self.grid.as_ref()?).ok()?;
        let loader = PixbufLoader::with_type("png").ok()?;
        loader.write(&bytes).ok()?;
        loader.close().ok()?;
        loader.pixbuf()
    }
}

#[derive(PartialEq, Clone, Copy)]
pub enum Sign {
    Idle,
    Voice(f64),
    Thinking,
    Steady,
}

/// The terminal cursor's half period, in seconds.
pub const BLINK: f64 = 0.53;

/// The only corner radius of a card; a lower surface is a pill.
pub const RADIUS: f64 = 24.;

#[derive(Default)]
pub struct Tween {
    from: f64,
    to: f64,
    start: f64,
    duration: f64,
}
impl Tween {
    pub fn goal(&self) -> f64 {
        self.to
    }
    pub fn value(&self, now: f64) -> f64 {
        if self.duration == 0. {
            return self.to;
        }
        let t = ((now - self.start) / self.duration).clamp(0., 1.);
        self.to + (self.from - self.to) * (1. - t).powi(3)
    }
    pub fn snap(&mut self, value: f64) {
        self.from = value;
        self.to = value;
        self.duration = 0.;
    }
    pub fn set(&mut self, value: f64, now: f64, duration: f64) {
        if (self.to - value).abs() < 0.01 {
            return;
        }
        self.from = self.value(now);
        self.to = value;
        self.start = now;
        self.duration = duration;
    }
    pub fn running(&self, now: f64) -> bool {
        now < self.start + self.duration
    }
}

pub fn text(
    win: &gtk::Window,
    content: &str,
    size: f64,
    alpha: f64,
    medium: bool,
    width: f64,
) -> Layout {
    let layout = win.create_pango_layout(Some(&content.replace('\0', "�")));
    let mut font = pango::FontDescription::from_string("Inter, Noto Sans, sans-serif");
    font.set_absolute_size(size * SCALE as f64);
    if medium {
        font.set_weight(pango::Weight::Medium);
    }
    layout.set_font_description(Some(&font));
    let attrs = pango::AttrList::new();
    attrs.insert(pango::AttrColor::new_foreground(65535, 65278, 64764));
    attrs.insert(pango::AttrInt::new_foreground_alpha(
        (alpha * 65535.) as u16,
    ));
    layout.set_attributes(Some(&attrs));
    // A whole step of about 1.45, or the rows fall unevenly on the pixel grid.
    let row = win.create_pango_layout(Some("Aя"));
    row.set_font_description(Some(&font));
    let spacing = ((size * 1.45).round() as i32 - row.pixel_size().1).max(0);
    layout.set_spacing(spacing * SCALE);
    if width > 0. {
        layout.set_width((width * SCALE as f64) as i32);
        layout.set_wrap(pango::WrapMode::WordChar);
    }
    layout
}

pub fn height(l: &Layout) -> f64 {
    l.pixel_size().1 as f64
}

#[derive(Default)]
pub struct Thought {
    pub layout: Option<Layout>,
    pub extent: Tween,
    scroll: Tween,
    alpha: Tween,
    last: String,
}
impl Thought {
    pub fn update(&mut self, win: &gtk::Window, content: &str, width: f64, now: f64) {
        if self.last == content {
            return;
        }
        if content.is_empty() {
            self.last.clear();
            self.extent.set(0., now, 0.18);
            self.alpha.set(0., now, 0.12);
            return;
        }
        let l = text(win, content, 13., 0.66, false, width);
        let mut iter = l.iter();
        for _ in 6..l.line_count() {
            iter.next_line();
        }
        let first = iter.line_extents().1.y();
        let top = (first / SCALE) as f64;
        // Measured between the rows themselves: a row of another script may be
        // taller, and the card must not breathe while rolling.
        while iter.next_line() {}
        let last = iter.line_extents().1;
        let visible = ((last.y() + last.height() - first) as f64 / SCALE as f64).round();
        // A burst or a snapshot can replace many lines at once. Only roll one
        // line into view, never scroll back through old paragraphs.
        let moved =
            self.last != content && !self.last.is_empty() && !content.starts_with(&self.last);
        if self.last.is_empty() {
            self.scroll.snap(top);
        } else if moved
            && content.lines().count() == 7
            && self.last.lines().skip(1).eq(content.lines().take(6))
        {
            let step = (visible + (l.spacing() / SCALE) as f64) / 6.;
            self.scroll.snap((top - step).max(0.));
        } else if (top - self.scroll.value(now)).abs() > 24. {
            self.scroll.snap((top - 20.).max(0.));
        }
        self.scroll.set(top, now, 0.135);
        self.extent.set(visible, now, 0.18);
        self.alpha.set(1., now, 0.12);
        self.layout = Some(l);
        self.last = content.to_owned();
    }
    pub fn paint(&self, win: &gtk::Window, c: &Context, b: Rect, now: f64) {
        let Some(l) = &self.layout else { return };
        let alpha = self.alpha.value(now);
        if alpha < 0.01 || b.h < 1. {
            return;
        }
        c.save().unwrap();
        c.rectangle(b.x, b.y, b.w, b.h);
        c.clip();
        c.push_group();
        gtk::render_layout(
            &win.style_context(),
            c,
            b.x,
            b.y - self.scroll.value(now),
            l,
        );
        c.pop_group_to_source().unwrap();
        let mask = LinearGradient::new(0., b.y, 0., b.y + b.h);
        let fade = if l.line_count() >= 6 { 0.52 } else { 0.9 };
        mask.add_color_stop_rgba(0., 1., 1., 1., alpha * fade);
        mask.add_color_stop_rgba(0.95, 1., 1., 1., alpha);
        c.mask(&mask).unwrap();
        c.restore().unwrap();
    }
}

pub struct Scene<'a> {
    pub c: &'a Context,
    pub win: &'a gtk::Window,
    pub now: f64,
    pub hits: Vec<(&'static str, Rect)>,
    pub hover: &'a str,
    pub pressed: &'a str,
    pub thinking_since: f64,
}
impl Scene<'_> {
    pub fn label(&self, l: &Layout, x: f64, y: f64) {
        gtk::render_layout(&self.win.style_context(), self.c, x.round(), y.round(), l);
        self.c.new_path();
    }
    pub fn button(&mut self, op: &'static str, caption: &str, b: Rect, primary: bool) {
        self.hits.push((op, b));
        let c = self.c;
        let alpha = match (primary, self.pressed == op, self.hover == op) {
            (true, true, _) => 0.84,
            (true, _, true) => 0.92,
            (true, _, _) => 1.,
            (false, true, _) => 0.24,
            (false, _, true) => 0.17,
            (false, _, _) => 0.10,
        };
        b.rounded(c, 10.);
        c.set_source_rgba(1., 0.99, 0.97, alpha);
        c.fill().unwrap();
        let l = text(self.win, caption, 14., 0.96, true, 0.);
        l.set_width((b.w - 16.) as i32 * SCALE);
        l.set_ellipsize(pango::EllipsizeMode::End);
        l.set_alignment(pango::Alignment::Center);
        if primary {
            let attrs = pango::AttrList::new();
            attrs.insert(pango::AttrColor::new_foreground(7500, 7200, 7100));
            l.set_attributes(Some(&attrs));
        }
        self.label(&l, b.x + 8., b.y + (b.h - height(&l)) / 2.);
    }
    /// Kvist's `>_`, 18 px: the chevron stands, the underscore tells the phase.
    pub fn sign(&self, x: f64, y: f64, sign: Sign) {
        let c = self.c;
        let (length, shown) = match sign {
            Sign::Voice(level) => (5. + 6. * level, true),
            // Counted from the start of the thought: the underscore shows first.
            Sign::Thinking => {
                let halves = ((self.now - self.thinking_since) / BLINK) as u64;
                (8., halves.is_multiple_of(2))
            }
            Sign::Idle | Sign::Steady => (8., true),
        };
        if sign == Sign::Idle {
            c.set_source_rgba(1., 0.99, 0.97, 0.48);
        } else {
            c.set_source_rgb(67. / 255., 211. / 255., 1.);
        }
        c.set_line_width(2.2);
        c.set_line_cap(LineCap::Round);
        c.set_line_join(LineJoin::Round);
        c.move_to(x + 1.2, y - 5.5);
        c.line_to(x + 6., y - 0.5);
        c.line_to(x + 1.2, y + 4.5);
        c.stroke().unwrap();
        if shown {
            // The round caps add the line width to the visible length.
            c.move_to(x + 9.1, y + 4.5);
            c.line_to(x + 9.1 + length - 2.2, y + 4.5);
            c.stroke().unwrap();
        }
    }
    pub fn icon(&mut self, op: &'static str, x: f64, y: f64, recording: bool) {
        let c = self.c;
        self.hits.push((op, Rect::new(x - 20., y - 20., 40., 40.)));
        c.save().unwrap();
        c.translate(x, y);
        if self.pressed == op {
            c.scale(0.91, 0.91);
        }
        let hover = self.hover == op;
        c.set_line_width(1.8);
        c.set_line_cap(LineCap::Round);
        if op == "submit" {
            c.arc(0., 0., 16., 0., TAU);
            c.set_source_rgba(1., 0.99, 0.97, if hover { 1. } else { 0.92 });
            c.fill().unwrap();
            c.set_source_rgb(0.16, 0.15, 0.15);
            c.move_to(0., 6.5);
            c.line_to(0., -6.);
            c.move_to(-5.5, -0.8);
            c.line_to(0., -6.3);
            c.line_to(5.5, -0.8);
            c.stroke().unwrap();
        } else if op == "stop" {
            c.arc(0., 0., 12., 0., TAU);
            c.set_source_rgba(1., 1., 1., if hover { 0.28 } else { 0.13 });
            c.fill().unwrap();
            // An even side on a whole-pixel centre keeps the edges sharp.
            Rect::new(-5., -5., 10., 10.).rounded(c, 2.);
            c.set_source_rgb(1., 0.99, 0.97);
            c.fill().unwrap();
        } else {
            if hover || recording {
                c.arc(0., 0., 17., 0., TAU);
                c.set_source_rgba(1., 1., 1., 0.13);
                c.fill().unwrap();
            }
            if recording {
                c.set_source_rgb(1., 0.59, 0.5);
            } else {
                c.set_source_rgba(1., 1., 1., 0.86);
            }
            Rect::new(-3.6, -10., 7.2, 13.5).rounded(c, 3.6);
            c.move_to(-7.4, 0.);
            c.arc_negative(0., 0., 7.4, PI, 0.);
            c.move_to(0., 7.4);
            c.line_to(0., 10.5);
            c.stroke().unwrap();
        }
        c.restore().unwrap();
    }
    pub fn grid(&mut self, im: &Pixbuf, b: Rect, mark: Option<(f64, f64)>) {
        let c = self.c;
        self.hits.push(("point", b));
        c.save().unwrap();
        b.rounded(c, 10.);
        c.clip();
        c.translate(b.x, b.y);
        c.scale(b.w / im.width() as f64, b.h / im.height() as f64);
        c.set_source_pixbuf(im, 0., 0.);
        c.paint().unwrap();
        c.restore().unwrap();
        for i in 0..9 {
            let x = b.x + (i % 3) as f64 * b.w / 3.;
            let y = b.y + (i / 3) as f64 * b.h / 3.;
            c.rectangle(x, y, b.w / 3., b.h / 3.);
            c.set_source_rgba(0.28, 0.48, 0.86, 0.9);
            c.set_line_width(1.);
            c.stroke().unwrap();
            Rect::new(x + 2., y + 2., 17., 17.).rounded(c, 6.);
            c.set_source_rgba(0.1, 0.12, 0.2, 0.88);
            c.fill().unwrap();
            let l = text(self.win, &(i + 1).to_string(), 12., 1., true, 0.);
            self.label(&l, x + 7., y + 3.);
        }
        if let Some((x, y)) = mark {
            c.new_path();
            c.arc(b.x + x * b.w, b.y + y * b.h, 8., 0., TAU);
            c.set_source_rgb(1., 0.37, 0.19);
            c.set_line_width(3.);
            c.stroke().unwrap();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fold_is_continuous_when_interrupted() {
        let mut t = Tween::default();
        t.snap(125.);
        t.set(0., 0., 0.29);
        let half = t.value(0.12);
        assert!(half > 0. && half < 125.);
        t.set(28., 0.12, 0.14);
        assert_eq!(t.value(0.12), half);
        assert_eq!(t.value(0.3), 28.);
    }
}
