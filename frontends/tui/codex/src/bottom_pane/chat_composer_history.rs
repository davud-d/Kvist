// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/chat_composer_history.rs
// (rust-v0.57.0), Apache-2.0. Modified for Kvist: the workspace's earlier inputs
// arrive whole from `--session-op input-history` (docs/UI_API.md §8a) instead
// of one entry at a time from Codex's history log.

/// State machine that manages shell-style history navigation (Up/Down) inside
/// the chat composer. This struct is intentionally decoupled from the
/// rendering widget so the logic remains isolated and easier to test.
pub(crate) struct ChatComposerHistory {
    /// The workspace's inputs from earlier launches, oldest first.
    persistent_history: Vec<String>,

    /// Messages submitted by the user *during this UI session* (newest at END).
    local_history: Vec<String>,

    /// Current cursor within the combined (persistent + local) history. `None`
    /// indicates the user is *not* currently browsing history.
    history_cursor: Option<isize>,

    /// The text that was last inserted into the composer as a result of
    /// history navigation. Used to decide if further Up/Down presses should be
    /// treated as navigation versus normal cursor movement.
    last_history_text: Option<String>,
}

impl ChatComposerHistory {
    pub fn new() -> Self {
        Self {
            persistent_history: Vec::new(),
            local_history: Vec::new(),
            history_cursor: None,
            last_history_text: None,
        }
    }

    /// The earlier launches' inputs, oldest first; navigation starts over.
    pub fn set_persistent(&mut self, entries: Vec<String>) {
        self.persistent_history = entries;
        self.history_cursor = None;
        self.last_history_text = None;
    }

    /// Record a message submitted by the user in the current session so it can
    /// be recalled later.
    pub fn record_local_submission(&mut self, text: &str) {
        if text.is_empty() {
            return;
        }

        self.history_cursor = None;
        self.last_history_text = None;

        // Avoid inserting a duplicate if identical to the previous entry.
        if self.local_history.last().is_some_and(|prev| prev == text) {
            return;
        }

        self.local_history.push(text.to_string());
    }

    /// Reset navigation tracking so the next Up key resumes from the latest entry.
    pub fn reset_navigation(&mut self) {
        self.history_cursor = None;
        self.last_history_text = None;
    }

    fn total_entries(&self) -> usize {
        self.persistent_history.len() + self.local_history.len()
    }

    /// Should Up/Down key presses be interpreted as history navigation given
    /// the current content and cursor position of `textarea`?
    pub fn should_handle_navigation(&self, text: &str, cursor: usize) -> bool {
        if self.total_entries() == 0 {
            return false;
        }

        if text.is_empty() {
            return true;
        }

        // Textarea is not empty – only navigate when cursor is at start and
        // text matches last recalled history entry so regular editing is not
        // hijacked.
        if cursor != 0 {
            return false;
        }

        matches!(&self.last_history_text, Some(prev) if prev == text)
    }

    /// Handle <Up>. Returns the text to show, if any.
    pub fn navigate_up(&mut self) -> Option<String> {
        let total_entries = self.total_entries();
        if total_entries == 0 {
            return None;
        }

        let next_idx = match self.history_cursor {
            None => (total_entries as isize) - 1,
            Some(0) => return None, // already at oldest
            Some(idx) => idx - 1,
        };

        self.history_cursor = Some(next_idx);
        self.populate_history_at_index(next_idx as usize)
    }

    /// Handle <Down>.
    pub fn navigate_down(&mut self) -> Option<String> {
        let total_entries = self.total_entries();
        if total_entries == 0 {
            return None;
        }

        let next_idx_opt = match self.history_cursor {
            None => return None, // not browsing
            Some(idx) if (idx as usize) + 1 >= total_entries => None,
            Some(idx) => Some(idx + 1),
        };

        match next_idx_opt {
            Some(idx) => {
                self.history_cursor = Some(idx);
                self.populate_history_at_index(idx as usize)
            }
            None => {
                // Past newest – clear and exit browsing mode.
                self.history_cursor = None;
                self.last_history_text = None;
                Some(String::new())
            }
        }
    }

    fn populate_history_at_index(&mut self, global_idx: usize) -> Option<String> {
        let persistent = self.persistent_history.len();
        let text = if global_idx < persistent {
            self.persistent_history.get(global_idx)
        } else {
            self.local_history.get(global_idx - persistent)
        }?
        .clone();
        self.last_history_text = Some(text.clone());
        Some(text)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn up_walks_from_this_launch_back_into_earlier_ones_and_down_returns() {
        let mut history = ChatComposerHistory::new();
        history.set_persistent(vec!["old one".into(), "old two".into()]);
        history.record_local_submission("new");
        assert!(history.should_handle_navigation("", 0));
        assert_eq!(history.navigate_up().as_deref(), Some("new"));
        assert_eq!(history.navigate_up().as_deref(), Some("old two"));
        assert_eq!(history.navigate_up().as_deref(), Some("old one"));
        assert_eq!(history.navigate_up(), None, "already at the oldest");
        assert_eq!(history.navigate_down().as_deref(), Some("old two"));
        assert_eq!(history.navigate_down().as_deref(), Some("new"));
        assert_eq!(history.navigate_down().as_deref(), Some(""));
    }

    #[test]
    fn editing_a_recalled_entry_stops_navigation() {
        let mut history = ChatComposerHistory::new();
        history.record_local_submission("fix it");
        assert_eq!(history.navigate_up().as_deref(), Some("fix it"));
        assert!(history.should_handle_navigation("fix it", 0));
        assert!(!history.should_handle_navigation("fix it now", 0));
        assert!(!history.should_handle_navigation("fix it", 3));
    }
}
