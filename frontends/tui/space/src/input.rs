// The message being written: text, a cursor, the earlier messages to step
// through with ↑ and ↓, and its layout in rows of a given width.

use unicode_width::UnicodeWidthChar;

#[derive(Default)]
pub struct Input {
    pub text: String,
    /// A byte offset on a character boundary.
    pub cursor: usize,
    /// Where a selection began, the cursor being its other end; `None` when nothing is selected.
    anchor: Option<usize>,
    history: Vec<String>,
    /// Where ↑/↓ is in the history; `None` while writing a new message.
    browsing: Option<usize>,
    draft: String,
    /// The width the message was last drawn at, so ↑/↓ move by the rows on screen; 0 before that.
    pub width: u16,
    /// Shell mode: the message is a command the person runs themselves; `text` holds it without its "!".
    pub shell: bool,
}

/// The mark that starts a shell-mode message, as in Claude Code.
pub const SHELL_MARK: char = '!';

/// A row on screen: the bytes it shows, `start..end`, and where the following row begins.
struct Row {
    start: usize,
    end: usize,
    next: usize,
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

    /// ↓ would move nowhere: the cursor ends a message that is not from the history.
    pub fn at_end(&self) -> bool {
        self.browsing.is_none() && self.cursor == self.text.len()
    }

    pub fn take(&mut self) -> String {
        self.cursor = 0;
        self.browsing = None;
        self.anchor = None;
        self.shell = false;
        std::mem::take(&mut self.text)
    }

    /// The message as it is sent: a shell-mode command starts with its "!"; `None` when there is nothing to send.
    pub fn message(&self) -> Option<String> {
        let text = self.text.trim();
        if text.is_empty() {
            return None;
        }
        Some(if self.shell { format!("{SHELL_MARK}{text}") } else { text.to_string() })
    }

    /// "!" typed into the empty field switches it to shell mode; false when the "!" is just a letter.
    pub fn enter_shell(&mut self) -> bool {
        if self.shell || !self.text.is_empty() {
            return false;
        }
        self.shell = true;
        true
    }

    /// Backspace, Esc or Ctrl+U on the empty shell field leave the mode, as they would erase a typed "!".
    pub fn leave_shell(&mut self) -> bool {
        if !self.shell || !self.text.is_empty() {
            return false;
        }
        self.shell = false;
        true
    }

    /// Text that came to start with "!" by an edit (the letter before it erased, a "!" typed at the start) is a
    /// command for the core, so the field says so: as in Claude Code, the mode takes the "!".
    pub fn absorb_mark(&mut self) {
        if self.shell || !self.text.starts_with(SHELL_MARK) {
            return;
        }
        self.shell = true;
        self.text.remove(0);
        self.cursor = self.cursor.saturating_sub(SHELL_MARK.len_utf8());
        self.anchor = None;
    }

    /// Puts a sent message back in the mode it was sent in.
    fn recall(&mut self, message: &str) {
        match message.strip_prefix(SHELL_MARK) {
            Some(command) => {
                self.shell = true;
                self.set(command);
            }
            None => {
                self.shell = false;
                self.set(message);
            }
        }
    }

    /// What ↓ past the newest message brings back, the mode included.
    fn sent_form(&self) -> String {
        if self.shell { format!("{SHELL_MARK}{}", self.text) } else { self.text.clone() }
    }

    pub fn set(&mut self, text: &str) {
        self.text = text.to_string();
        self.cursor = self.text.len();
        self.anchor = None;
    }

    pub fn insert(&mut self, text: &str) {
        // A pasted Windows line end is one line break.
        let text = text.replace("\r\n", "\n").replace('\r', "\n");
        // Typing over a selection replaces it.
        self.delete_selection();
        self.text.insert_str(self.cursor, &text);
        self.cursor += text.len();
    }

    /// A character typed on the keyboard: three dashes in a row become a long dash.
    pub fn type_char(&mut self, ch: char) {
        let mut buffer = [0u8; 4];
        self.insert(ch.encode_utf8(&mut buffer));
        if ch == '-' && self.text[..self.cursor].ends_with("---") {
            let start = self.cursor - "---".len();
            self.text.replace_range(start..self.cursor, "—");
            self.cursor = start + "—".len();
        }
    }

    /// The selected bytes in reading order; `None` when nothing is selected.
    pub fn selection(&self) -> Option<(usize, usize)> {
        let anchor = self.anchor?;
        match anchor.cmp(&self.cursor) {
            std::cmp::Ordering::Less => Some((anchor, self.cursor)),
            std::cmp::Ordering::Greater => Some((self.cursor, anchor)),
            std::cmp::Ordering::Equal => None,
        }
    }

    pub fn has_selection(&self) -> bool {
        self.selection().is_some()
    }

    /// Gives up the selection, leaving the cursor where it is.
    pub fn unselect(&mut self) {
        self.anchor = None;
    }

    /// Selects the whole message, the cursor at its end.
    pub fn select_all(&mut self) {
        if self.text.is_empty() {
            return;
        }
        self.anchor = Some(0);
        self.cursor = self.text.len();
    }

    /// Removes the selected text; false when nothing was selected.
    pub fn delete_selection(&mut self) -> bool {
        let selected = self.selection();
        self.anchor = None;
        let Some((start, end)) = selected else { return false };
        self.text.replace_range(start..end, "");
        self.cursor = start;
        true
    }

    /// The cells of each drawn row that lie inside the selection: (row, from, to), `to` exclusive.
    pub fn marked(&self, width: u16) -> Vec<(usize, u16, u16)> {
        let Some((start, end)) = self.selection() else { return Vec::new() };
        let mut marks = Vec::new();
        for (n, row) in self.layout(width, false).iter().enumerate() {
            if row.end <= start || row.start >= end {
                continue;
            }
            let from = if start <= row.start { 0 } else { cells(&self.text[row.start..start], false) };
            let to = if end >= row.end { cells(&self.text[row.start..row.end], false) } else { cells(&self.text[row.start..end], false) };
            marks.push((n, from as u16, to as u16));
        }
        marks
    }

    fn prev_boundary(&self, at: usize) -> usize {
        self.text[..at].char_indices().next_back().map_or(0, |(i, _)| i)
    }

    fn next_boundary(&self, at: usize) -> usize {
        self.text[at..].chars().next().map_or(at, |c| at + c.len_utf8())
    }

    pub fn backspace(&mut self) {
        if self.delete_selection() {
            return;
        }
        if self.cursor == 0 {
            return;
        }
        let start = self.prev_boundary(self.cursor);
        self.text.replace_range(start..self.cursor, "");
        self.cursor = start;
    }

    pub fn delete(&mut self) {
        if self.delete_selection() {
            return;
        }
        let end = self.next_boundary(self.cursor);
        self.text.replace_range(self.cursor..end, "");
    }

    pub fn left(&mut self) {
        self.anchor = None;
        self.cursor = self.prev_boundary(self.cursor);
    }

    pub fn right(&mut self) {
        self.anchor = None;
        self.cursor = self.next_boundary(self.cursor);
    }

    fn word_start(&self) -> usize {
        let before = &self.text[..self.cursor];
        let trimmed = before.trim_end();
        trimmed.rfind(char::is_whitespace).map_or(0, |i| i + trimmed[i..].chars().next().map_or(1, char::len_utf8))
    }

    pub fn word_left(&mut self) {
        self.anchor = None;
        self.cursor = self.word_start();
    }

    pub fn word_right(&mut self) {
        self.anchor = None;
        let after = &self.text[self.cursor..];
        let skip = after.len() - after.trim_start().len();
        let word = after[skip..].find(char::is_whitespace).unwrap_or(after.len() - skip);
        self.cursor += skip + word;
    }

    pub fn delete_word(&mut self) {
        if self.delete_selection() {
            return;
        }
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
        self.anchor = None;
        self.cursor = self.line_start();
    }

    pub fn end(&mut self) {
        self.anchor = None;
        self.cursor = self.line_end();
    }

    pub fn kill_to_start(&mut self) {
        if self.delete_selection() {
            return;
        }
        let start = self.line_start();
        self.text.replace_range(start..self.cursor, "");
        self.cursor = start;
    }

    pub fn kill_to_end(&mut self) {
        if self.delete_selection() {
            return;
        }
        let end = self.line_end();
        self.text.replace_range(self.cursor..end, "");
    }

    /// ↑: the row above; from the first row the start of the message; from there the previous message.
    pub fn up(&mut self) {
        self.anchor = None;
        let rows = self.layout(self.width, false);
        let at = self.row_of(&rows);
        if at > 0 {
            self.cursor = self.move_to(&rows, at, at - 1);
            return;
        }
        if self.cursor > 0 {
            self.cursor = 0;
            return;
        }
        let next = match self.browsing {
            None if !self.history.is_empty() => {
                self.draft = self.sent_form();
                self.history.len() - 1
            }
            Some(at) if at > 0 => at - 1,
            _ => return,
        };
        self.browsing = Some(next);
        self.recall(&self.history[next].clone());
        // At the start, so the next ↑ goes on to the message before.
        self.cursor = 0;
    }

    /// ↓: the row below; from the last row the end of the message; from there the next message (and then the draft).
    pub fn down(&mut self) {
        self.anchor = None;
        let rows = self.layout(self.width, false);
        let at = self.row_of(&rows);
        if at + 1 < rows.len() {
            self.cursor = self.move_to(&rows, at, at + 1);
            return;
        }
        if self.cursor < self.text.len() {
            self.cursor = self.text.len();
            return;
        }
        let Some(at) = self.browsing else { return };
        if at + 1 < self.history.len() {
            self.browsing = Some(at + 1);
            self.recall(&self.history[at + 1].clone());
        } else {
            self.browsing = None;
            let draft = std::mem::take(&mut self.draft);
            self.recall(&draft);
        }
    }

    /// The text cut into rows of `width` cells, and the cursor's row and column.
    pub fn rows(&self, width: u16, mask: bool) -> (Vec<String>, (usize, u16)) {
        let layout = self.layout(width, mask);
        let row = self.row_of(&layout);
        let column = cells(&self.text[layout[row].start..self.cursor], mask);
        let rows = layout
            .iter()
            .map(|r| self.text[r.start..r.end].chars().map(|c| if mask { '•' } else { c }).collect())
            .collect();
        (rows, (row, column as u16))
    }

    /// Wraps between words; only a word wider than a row is cut. The space that does not fit
    /// ends its row unseen, so no row starts with it.
    fn layout(&self, width: u16, mask: bool) -> Vec<Row> {
        let width = if width == 0 { usize::MAX } else { usize::from(width.max(2)) };
        let mut rows = Vec::new();
        let (mut start, mut used) = (0, 0);
        let mut word = None;
        for (at, ch) in self.text.char_indices() {
            let w = cell(ch, mask);
            if ch == '\n' || (ch == ' ' && used + w > width) {
                rows.push(Row { start, end: at, next: at + 1 });
                (start, used, word) = (at + 1, 0, None);
                continue;
            }
            if used + w > width {
                if let Some(from) = word.take() {
                    rows.push(Row { start, end: from, next: from });
                    start = from;
                    used = cells(&self.text[from..at], mask);
                }
                if used + w > width {
                    rows.push(Row { start, end: at, next: at });
                    (start, used) = (at, 0);
                }
            }
            used += w;
            if ch == ' ' {
                word = Some(at + 1);
            }
        }
        let len = self.text.len();
        rows.push(Row { start, end: len, next: len });
        // A full last row leaves the cursor after it nowhere to stand.
        if self.cursor >= len && used >= width {
            rows.push(Row { start: len, end: len, next: len });
        }
        rows
    }

    fn row_of(&self, rows: &[Row]) -> usize {
        rows.iter().rposition(|row| row.start <= self.cursor).unwrap_or(0)
    }

    /// The offset in row `to` under the cursor's column in row `from`, or the row's last position.
    fn move_to(&self, rows: &[Row], from: usize, to: usize) -> usize {
        let column = cells(&self.text[rows[from].start..self.cursor], false);
        let row = &rows[to];
        // Where a row runs straight into the next, its end is already the next row's start.
        let last = if row.end == row.next && to + 1 < rows.len() { self.prev_boundary(row.end) } else { row.end };
        let mut used = 0;
        for (at, ch) in self.text[row.start..last].char_indices() {
            used += cell(ch, false);
            if used > column {
                return row.start + at;
            }
        }
        last
    }
}

fn cell(ch: char, mask: bool) -> usize {
    if mask { 1 } else { ch.width().unwrap_or(0) }
}

fn cells(text: &str, mask: bool) -> usize {
    text.chars().map(|ch| cell(ch, mask)).sum()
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
        assert_eq!((input.text.as_str(), input.cursor), ("a\nbc", 0), "first to the very start");
        input.up();
        assert_eq!((input.text.as_str(), input.cursor), ("old", 0));
        input.down();
        assert_eq!((input.text.as_str(), input.cursor), ("old", 3), "first to the very end");
        input.down();
        assert_eq!(input.text, "a\nbc", "the draft comes back");
    }

    #[test]
    fn up_and_down_move_by_wrapped_rows() {
        let mut input = Input { width: 8, ..Input::default() };
        input.set_history(vec!["old".into()]);
        input.insert("один два три");
        assert_eq!(input.rows(8, false), (vec!["один два".into(), "три".into()], (1, 3)));
        input.up();
        assert_eq!(input.rows(8, false).1, (0, 3));
        input.down();
        assert_eq!(input.rows(8, false).1, (1, 3));
        input.up();
        input.up();
        assert_eq!((input.text.as_str(), input.cursor), ("один два три", 0));
    }

    #[test]
    fn rows_break_between_words() {
        let mut input = Input::default();
        input.insert("ab cde fghijkl");
        assert_eq!(input.rows(5, false).0, ["ab ", "cde ", "fghij", "kl"]);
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

    #[test]
    fn typing_over_a_selection_replaces_it_and_a_move_gives_it_up() {
        let mut input = Input::default();
        input.insert("привет мир");
        input.select_all();
        assert_eq!(input.selection(), Some((0, input.text.len())));
        input.insert("ок");
        assert_eq!((input.text.as_str(), input.cursor), ("ок", 4));
        assert!(!input.has_selection());
        input.select_all();
        input.word_left();
        assert!(!input.has_selection(), "a move collapses the selection");
        input.select_all();
        input.backspace();
        assert!(input.is_empty() && !input.has_selection());
        input.set("abc");
        input.select_all();
        input.delete();
        assert!(input.is_empty());
        input.set("abc");
        input.select_all();
        input.delete_word();
        assert!(input.is_empty());
    }

    #[test]
    fn an_empty_message_selects_nothing() {
        let mut input = Input::default();
        input.select_all();
        assert!(!input.has_selection());
        input.insert("a");
        assert_eq!(input.text, "a", "no phantom selection from the empty one");
    }

    #[test]
    fn a_selection_covers_the_rows_it_touches() {
        let mut input = Input::default();
        input.insert("ab cde");
        input.select_all();
        assert_eq!(input.marked(5), [(0, 0, 3), (1, 0, 3)]);
        input.set("abcdef");
        input.select_all();
        assert_eq!(input.marked(4), [(0, 0, 4), (1, 0, 2)]);
        input.set("abcd");
        input.select_all();
        assert_eq!(input.marked(4), [(0, 0, 4)], "the empty row the full line leaves gets no mark");
    }

    #[test]
    fn three_typed_dashes_become_a_long_dash() {
        let mut input = Input::default();
        input.set("привет ");
        input.type_char('-');
        input.type_char('-');
        assert_eq!(input.text, "привет --", "two dashes are not enough");
        input.type_char('-');
        assert_eq!((input.text.as_str(), input.cursor), ("привет —", "привет —".len()));
        input.type_char('-');
        assert_eq!(input.text, "привет —-", "a fourth dash stays");
        input.set("---");
        assert_eq!(input.text, "---", "the text was set, not typed");
    }

    #[test]
    fn three_dashes_typed_mid_text_replace_only_themselves() {
        let mut input = Input::default();
        input.set("a b");
        input.left();
        for ch in "---".chars() {
            input.type_char(ch);
        }
        assert_eq!((input.text.as_str(), input.cursor), ("a —b", "a —".len()));
        input.insert("---");
        assert_eq!(input.text, "a —---b", "pasted dashes are left as they came");
    }
}
