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

#[derive(Debug, Default)]
pub struct Stages {
    pub stream: String,
    stages: Vec<Stage>,
}

#[derive(Debug)]
struct Stage {
    start: Instant,
    active: String,
    done: Option<(Instant, String, Instant)>,
}

const FADE: Duration = Duration::from_millis(240);
const HOLD: Duration = Duration::from_secs(2);

#[derive(Debug, PartialEq)]
pub enum Shade {
    Bright,
    Gray,
    Faint,
}

impl Stages {
    pub fn active(&mut self, line: String, now: Instant) {
        let start = self.stages.last().and_then(|s| s.done.as_ref()).map_or(now, |d| now.max(d.2));
        self.stages.retain(|s| s.done.as_ref().is_some_and(|d| d.2 > now));
        self.stages.push(Stage { start, active: line, done: None });
    }

    pub fn complete(&mut self, line: String, now: Instant) {
        let Some(stage) = self.stages.last_mut() else { return };
        let fade = now.max(stage.start);
        let end = fade + FADE + HOLD + ERASE * line.chars().count() as u32;
        stage.done = Some((fade, line, end));
    }

    pub fn frame(&self, now: Instant) -> Option<(String, Shade)> {
        let stage = self.stages.iter().rev().find(|s| s.start <= now)?;
        if let Some((fade, line, end)) = &stage.done
            && now >= *fade
        {
            if now >= *end {
                return None;
            }
            let elapsed = now - *fade;
            if elapsed < FADE {
                let shade = if elapsed < FADE / 2 { Shade::Gray } else { Shade::Faint };
                return Some((stage.active.clone(), shade));
            }
            let erased = (elapsed - FADE).saturating_sub(HOLD).as_millis() / ERASE.as_millis();
            let keep = line.chars().count().saturating_sub(erased as usize);
            return Some((line.chars().take(keep).collect(), Shade::Bright));
        }
        let mut ms = (now - stage.start).as_millis();
        let mut shown = String::new();
        for (i, c) in stage.active.chars().enumerate() {
            let delay = u128::from(KEYS[i % KEYS.len()]);
            if ms < delay {
                break;
            }
            ms -= delay;
            shown.push(c);
        }
        Some((shown, Shade::Bright))
    }
}

#[test]
fn stages_fade_hold_erase_and_type_after_commit() {
    let start = Instant::now();
    let mut stages = Stages::default();
    stages.active("Ищу…".into(), start);
    let done = start + Duration::from_secs(1);
    stages.complete("Искала.".into(), done);
    stages.active("Читаю…".into(), done);
    assert_eq!(stages.frame(done), Some(("Ищу…".into(), Shade::Gray)));
    assert_eq!(stages.frame(done + FADE / 2), Some(("Ищу…".into(), Shade::Faint)));
    let hold = done + FADE;
    assert_eq!(stages.frame(hold), Some(("Искала.".into(), Shade::Bright)));
    assert_eq!(stages.frame(hold + HOLD - Duration::from_millis(1)), stages.frame(hold));
    assert_eq!(stages.frame(hold + HOLD + ERASE).unwrap().0, "Искала");
    let next = hold + HOLD + ERASE * 7;
    assert_eq!(stages.frame(next).unwrap().0, "");
    assert_eq!(stages.frame(next + Duration::from_millis(40)).unwrap().0, "Ч");
    stages.complete("Прочитала.".into(), next + Duration::from_secs(1));
    assert!(stages.frame(next + Duration::from_secs(5)).is_none());
}
