// The message being written: text, a cursor, the earlier messages to step
// through with ↑ and ↓, and its layout in rows of a given width.

use unicode_width::UnicodeWidthChar;

#[derive(Default)]
pub struct Input {
    pub text: String,
    /// A byte offset on a character boundary.
    pub cursor: usize,
    history: Vec<String>,
    /// Where ↑/↓ is in the history; `None` while writing a new message.
    browsing: Option<usize>,
    draft: String,
}

impl Input {
    pub fn set_history(&mut self, entries: Vec<String>) {
        self.history = entries;
    }

    pub fn remember(&mut self, text: &str) {
        if self.history.last().map(String::as_str) != Some(text) {
            self.history.push(text.to_string());
        }
    }

    /// ↑/↓ is walking the earlier messages.
    pub fn browsing(&self) -> bool {
        self.browsing.is_some()
    }

    pub fn is_empty(&self) -> bool {
        self.text.is_empty()
    }

    pub fn take(&mut self) -> String {
        self.cursor = 0;
        self.browsing = None;
        std::mem::take(&mut self.text)
    }

    pub fn set(&mut self, text: &str) {
        self.text = text.to_string();
        self.cursor = self.text.len();
    }

    pub fn insert(&mut self, text: &str) {
        // A pasted Windows line end is one line break.
        let text = text.replace("\r\n", "\n").replace('\r', "\n");
        self.text.insert_str(self.cursor, &text);
        self.cursor += text.len();
    }

    fn prev_boundary(&self, at: usize) -> usize {
        self.text[..at].char_indices().next_back().map_or(0, |(i, _)| i)
    }

    fn next_boundary(&self, at: usize) -> usize {
        self.text[at..].chars().next().map_or(at, |c| at + c.len_utf8())
    }

    pub fn backspace(&mut self) {
        if self.cursor == 0 {
            return;
        }
        let start = self.prev_boundary(self.cursor);
        self.text.replace_range(start..self.cursor, "");
        self.cursor = start;
    }

    pub fn delete(&mut self) {
        let end = self.next_boundary(self.cursor);
        self.text.replace_range(self.cursor..end, "");
    }

    pub fn left(&mut self) {
        self.cursor = self.prev_boundary(self.cursor);
    }

    pub fn right(&mut self) {
        self.cursor = self.next_boundary(self.cursor);
    }

    fn word_start(&self) -> usize {
        let before = &self.text[..self.cursor];
        let trimmed = before.trim_end();
        trimmed.rfind(char::is_whitespace).map_or(0, |i| i + trimmed[i..].chars().next().map_or(1, char::len_utf8))
    }

    pub fn word_left(&mut self) {
        self.cursor = self.word_start();
    }

    pub fn word_right(&mut self) {
        let after = &self.text[self.cursor..];
        let skip = after.len() - after.trim_start().len();
        let word = after[skip..].find(char::is_whitespace).unwrap_or(after.len() - skip);
        self.cursor += skip + word;
    }

    pub fn delete_word(&mut self) {
        let start = self.word_start();
        self.text.replace_range(start..self.cursor, "");
        self.cursor = start;
    }

    fn line_start(&self) -> usize {
        self.text[..self.cursor].rfind('\n').map_or(0, |i| i + 1)
    }

    fn line_end(&self) -> usize {
        self.text[self.cursor..].find('\n').map_or(self.text.len(), |i| self.cursor + i)
    }

    pub fn home(&mut self) {
        self.cursor = self.line_start();
    }

    pub fn end(&mut self) {
        self.cursor = self.line_end();
    }

    pub fn kill_to_start(&mut self) {
        let start = self.line_start();
        self.text.replace_range(start..self.cursor, "");
        self.cursor = start;
    }

    pub fn kill_to_end(&mut self) {
        let end = self.line_end();
        self.text.replace_range(self.cursor..end, "");
    }

    /// ↑: the line above, or from the first line the previous message.
    pub fn up(&mut self) {
        let start = self.line_start();
        if start > 0 {
            let column = self.text[start..self.cursor].chars().count();
            let above = self.text[..start - 1].rfind('\n').map_or(0, |i| i + 1);
            self.cursor = offset_at(&self.text, above, start - 1, column);
            return;
        }
        let next = match self.browsing {
            None if !self.history.is_empty() => {
                self.draft = self.text.clone();
                self.history.len() - 1
            }
            Some(at) if at > 0 => at - 1,
            _ => return,
        };
        self.browsing = Some(next);
        self.set(&self.history[next].clone());
    }

    /// ↓: the line below, or from the last line the next message (and then the draft).
    pub fn down(&mut self) {
        let end = self.line_end();
        if end < self.text.len() {
            let column = self.text[self.line_start()..self.cursor].chars().count();
            let below_end = self.text[end + 1..].find('\n').map_or(self.text.len(), |i| end + 1 + i);
            self.cursor = offset_at(&self.text, end + 1, below_end, column);
            return;
        }
        let Some(at) = self.browsing else { return };
        if at + 1 < self.history.len() {
            self.browsing = Some(at + 1);
            self.set(&self.history[at + 1].clone());
        } else {
            self.browsing = None;
            let draft = std::mem::take(&mut self.draft);
            self.set(&draft);
        }
    }

    /// The text cut into rows of `width` cells, and the cursor's row and column.
    pub fn rows(&self, width: u16, mask: bool) -> (Vec<String>, (usize, u16)) {
        let width = usize::from(width.max(2));
        let mut rows = vec![String::new()];
        let mut used = 0;
        let mut cursor = (0, 0u16);
        for (at, ch) in self.text.char_indices() {
            if at == self.cursor {
                cursor = (rows.len() - 1, used as u16);
            }
            if ch == '\n' {
                rows.push(String::new());
                used = 0;
                continue;
            }
            let shown = if mask { '•' } else { ch };
            let w = shown.width().unwrap_or(0);
            if used + w > width {
                rows.push(String::new());
                used = 0;
            }
            if let Some(row) = rows.last_mut() {
                row.push(shown);
            }
            used += w;
        }
        if self.cursor >= self.text.len() {
            if used >= width {
                rows.push(String::new());
                used = 0;
            }
            cursor = (rows.len() - 1, used as u16);
        }
        (rows, cursor)
    }
}

/// The offset `column` characters into the line `start..end`, or its end.
fn offset_at(text: &str, start: usize, end: usize, column: usize) -> usize {
    text[start..end].char_indices().nth(column).map_or(end, |(i, _)| start + i)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn editing_moves_by_characters_and_words() {
        let mut input = Input::default();
        input.insert("привет мир");
        input.backspace();
        assert_eq!(input.text, "привет ми");
        input.word_left();
        assert_eq!(input.cursor, "привет ".len());
        input.delete_word();
        assert_eq!((input.text.as_str(), input.cursor), ("ми", 0));
        input.right();
        input.delete();
        assert_eq!(input.text, "м");
    }

    #[test]
    fn up_and_down_walk_lines_then_history() {
        let mut input = Input::default();
        input.set_history(vec!["old".into()]);
        input.insert("a\nbc");
        input.up();
        assert_eq!(input.cursor, 1, "same column on the line above");
        input.up();
        assert_eq!(input.text, "old");
        input.down();
        assert_eq!(input.text, "a\nbc", "the draft comes back");
    }

    #[test]
    fn rows_wrap_and_place_the_cursor() {
        let mut input = Input::default();
        input.insert("abcdef\ngh");
        let (rows, cursor) = input.rows(4, false);
        assert_eq!(rows, ["abcd", "ef", "gh"]);
        assert_eq!(cursor, (2, 2));
        assert_eq!(input.rows(4, true).0[0], "••••");
    }
}
