// The live thought's heading, retyped in place: a new one is typed as by quick
// fingers, after the old one is rubbed out as by a held Backspace.

use std::time::{Duration, Instant};

/// A held key repeats evenly.
const ERASE: Duration = Duration::from_millis(28);
/// Fingers do not: the delays between key presses, taken in turn.
const KEYS: [u64; 8] = [32, 55, 24, 41, 78, 29, 47, 36];

/// The text of a thought's line that is nothing but a `**heading**`.
pub fn heading(line: &str) -> Option<&str> {
    let inner = line.trim().strip_prefix("**")?.strip_suffix("**")?.trim();
    (!inner.is_empty() && !inner.contains("**")).then_some(inner)
}

#[derive(Default)]
pub struct Typewriter {
    /// The thought the line belongs to.
    item: Option<usize>,
    shown: String,
    target: String,
    erasing: bool,
    /// What is on the line is a heading, not the plain "Thinking…".
    bright: bool,
    next_bright: bool,
    due: Option<Instant>,
}

impl Typewriter {
    /// What the line of thought `item` reads at `now`, and whether it is a heading.
    pub fn show(&mut self, item: usize, target: &str, bright: bool, now: Instant) -> (&str, bool) {
        if self.item != Some(item) {
            *self = Typewriter { item: Some(item), shown: target.into(), target: target.into(), bright, next_bright: bright, ..Typewriter::default() };
        }
        if self.target != target {
            self.target = target.into();
            self.next_bright = bright;
            self.erasing = true;
            self.due.get_or_insert(now);
        }
        while let Some(due) = self.due.filter(|due| *due <= now) {
            self.due = self.press(due);
        }
        (&self.shown, self.bright)
    }

    /// One key press made at `at`; when the next one comes, if any.
    fn press(&mut self, at: Instant) -> Option<Instant> {
        if self.erasing {
            self.shown.pop();
            if !self.shown.is_empty() {
                return Some(at + ERASE);
            }
            self.erasing = false;
            self.bright = self.next_bright;
        } else if let Some(next) = self.target[self.shown.len()..].chars().next() {
            self.shown.push(next);
        }
        let pause = KEYS[self.shown.chars().count() % KEYS.len()];
        (self.shown != self.target).then(|| at + Duration::from_millis(pause))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_whole_line_in_stars_is_a_heading() {
        assert_eq!(heading(" **Planning output** "), Some("Planning output"));
        assert_eq!(heading("this is **bold** inside"), None);
        assert_eq!(heading("**one** and **two**"), None);
        assert_eq!(heading("**unfinished"), None);
    }

    #[test]
    fn the_old_line_is_erased_before_the_new_one_is_typed() {
        let start = Instant::now();
        let at = |ms| start + Duration::from_millis(ms);
        let mut writer = Typewriter::default();
        assert_eq!(writer.show(0, "Thinking…", false, start), ("Thinking…", false));
        assert_eq!(writer.show(0, "Читаю", true, at(1)), ("Thinking", false));
        assert_eq!(writer.show(0, "Читаю", true, at(1 + 28 * 8)), ("", true));
        assert_eq!(writer.show(0, "Читаю", true, at(5000)), ("Читаю", true));
    }
}
