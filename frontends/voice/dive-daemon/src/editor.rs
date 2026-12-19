//! A per-draft undo stack for GTK 3's TextBuffer. Never retain submitted prompts.
use gtk::{TextBuffer, prelude::*};
use std::collections::VecDeque;

struct Edit {
    text: String,
    cursor: i32,
}
impl Edit {
    fn read(buffer: &TextBuffer) -> Self {
        let (a, b) = buffer.bounds();
        Self {
            text: buffer.text(&a, &b, true).unwrap_or_default().to_string(),
            cursor: buffer.cursor_position(),
        }
    }
}
#[derive(Default)]
pub struct History {
    undo: VecDeque<Edit>,
    redo: Vec<Edit>,
}
impl History {
    pub fn remember(&mut self, buffer: &TextBuffer) {
        self.redo.clear();
        let snapshot = Edit::read(buffer);
        if self
            .undo
            .back()
            .is_some_and(|last| last.text == snapshot.text)
        {
            return;
        }
        self.undo.push_back(snapshot);
        let mut bytes = self.undo.iter().map(|edit| edit.text.len()).sum::<usize>();
        while self.undo.len() > 80 || bytes > 2 * 1024 * 1024 {
            bytes -= self.undo.pop_front().unwrap().text.len();
        }
    }
    pub fn restore(&mut self, buffer: &TextBuffer, redo: bool) {
        let Some(edit) = (if redo {
            self.redo.pop()
        } else {
            self.undo.pop_back()
        }) else {
            return;
        };
        let current = Edit::read(buffer);
        if redo {
            self.undo.push_back(current);
        } else {
            self.redo.push(current);
        }
        buffer.set_text(&edit.text);
        buffer.place_cursor(&buffer.iter_at_offset(edit.cursor));
    }
}
