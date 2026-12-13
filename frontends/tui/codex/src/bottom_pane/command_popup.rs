// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/command_popup.rs
// (rust-v0.57.0), Apache-2.0. Modified for Kvist: one list of commands given
// at run time (the core's and this interface's) instead of Codex's built-in
// enum plus saved prompts. The rows are the latest Codex's: `›` before the
// selected one, which is filled across the width.

use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::widgets::WidgetRef;

use super::popup_consts::MAX_POPUP_ROWS;
use super::scroll_state::ScrollState;
use super::selection_popup_common::GenericDisplayRow;
use super::selection_popup_common::render_rows;
use crate::fuzzy_match::fuzzy_match;
use crate::slash_command::SlashCommand;
use crate::strings::strings;
use crate::style::selection_style;

pub(crate) struct CommandPopup {
    command_filter: String,
    commands: Vec<SlashCommand>,
    state: ScrollState,
}

impl CommandPopup {
    pub(crate) fn new(commands: Vec<SlashCommand>) -> Self {
        Self {
            command_filter: String::new(),
            commands,
            state: ScrollState::new(),
        }
    }

    pub(crate) fn set_commands(&mut self, commands: Vec<SlashCommand>) {
        self.commands = commands;
        let len = self.filtered_items().len();
        self.state.clamp_selection(len);
    }

    /// Update the filter string based on the current composer text. The text
    /// passed in is expected to start with a leading '/'. Everything after the
    /// *first* '/" on the *first* line becomes the active filter that is used
    /// to narrow down the list of available commands.
    pub(crate) fn on_composer_text_change(&mut self, text: String) {
        let first_line = text.lines().next().unwrap_or("");

        if first_line.starts_with('@') {
            self.command_filter = first_line.to_owned();
        } else if let Some(stripped) = first_line.strip_prefix('/') {
            // Extract the *first* token (sequence of non-whitespace
            // characters) after the slash so that `/clear something` still
            // shows the help for `/clear`.
            let token = stripped.trim_start();
            let cmd_token = token.split_whitespace().next().unwrap_or("");
            self.command_filter = cmd_token.to_string();
        } else {
            // The composer no longer starts with '/'. Reset the filter so the
            // popup shows the *full* command list if it is still displayed
            // for some reason.
            self.command_filter.clear();
        }

        // Reset or clamp selected index based on new filtered list.
        let matches_len = self.filtered_items().len();
        self.state.clamp_selection(matches_len);
        self.state
            .ensure_visible(matches_len, MAX_POPUP_ROWS.min(matches_len));
    }

    /// Determine the preferred height of the popup for a given width.
    /// Accounts for wrapped descriptions so that long tooltips don't overflow.
    pub(crate) fn calculate_required_height(&self, width: u16) -> u16 {
        use super::selection_popup_common::measure_rows_height;
        let rows = self.rows_from_matches(self.filtered());

        measure_rows_height(&rows, &self.state, MAX_POPUP_ROWS, width)
    }

    /// Fuzzy-filtered commands (indices into `commands`) with highlight
    /// indices and score, sorted by ascending score, then by name.
    fn filtered(&self) -> Vec<(usize, Option<Vec<usize>>, i32)> {
        let filter = self.command_filter.trim();
        if filter.is_empty() || filter.starts_with('@') {
            let query = filter.to_lowercase();
            return self.commands.iter().enumerate()
                .filter(|(_, cmd)| if query.is_empty() {
                    !cmd.name.starts_with('@')
                } else {
                    cmd.name.to_lowercase().starts_with(&query)
                })
                .map(|(i, _)| (i, None, 0))
                .collect();
        }

        let mut out: Vec<(usize, Option<Vec<usize>>, i32)> = Vec::new();
        for (idx, cmd) in self.commands.iter().enumerate() {
            if cmd.name.starts_with('@') {
                continue;
            }
            if let Some((indices, score)) = fuzzy_match(cmd.command(), filter) {
                out.push((idx, Some(indices), score));
            } else if cmd.aliases.iter().any(|alias| fuzzy_match(alias, filter).is_some()) {
                // An alias matched: offer the command without highlights.
                out.push((idx, None, i32::MAX / 2));
            }
        }
        out.sort_by(|a, b| {
            a.2.cmp(&b.2)
                .then_with(|| self.commands[a.0].name.cmp(&self.commands[b.0].name))
        });
        out
    }

    fn filtered_items(&self) -> Vec<usize> {
        self.filtered().into_iter().map(|(c, _, _)| c).collect()
    }

    fn rows_from_matches(
        &self,
        matches: Vec<(usize, Option<Vec<usize>>, i32)>,
    ) -> Vec<GenericDisplayRow> {
        matches
            .into_iter()
            .enumerate()
            .map(|(row, (idx, indices, _))| {
                let cmd = &self.commands[idx];
                let marker = if self.state.selected_idx == Some(row) { "›" } else { " " };
                GenericDisplayRow {
                    name: format!("{marker} {}{}", if cmd.name.starts_with('@') { "" } else { "/" }, cmd.command()),
                    // Past the marker, its space and the slash.
                    match_indices: indices.map(|v| v.into_iter().map(|i| i + 3).collect()),
                    display_shortcut: None,
                    description: Some(cmd.description().to_string()),
                    selection_style: Some(selection_style()),
                }
            })
            .collect()
    }

    /// Move the selection cursor one step up.
    pub(crate) fn move_up(&mut self) {
        let len = self.filtered_items().len();
        self.state.move_up_wrap(len);
        self.state.ensure_visible(len, MAX_POPUP_ROWS.min(len));
    }

    /// Move the selection cursor one step down.
    pub(crate) fn move_down(&mut self) {
        let matches_len = self.filtered_items().len();
        self.state.move_down_wrap(matches_len);
        self.state
            .ensure_visible(matches_len, MAX_POPUP_ROWS.min(matches_len));
    }

    /// Return currently selected command, if any.
    pub(crate) fn selected_item(&self) -> Option<SlashCommand> {
        let matches = self.filtered_items();
        self.state
            .selected_idx
            .and_then(|idx| matches.get(idx))
            .map(|&i| self.commands[i].clone())
    }
}

impl WidgetRef for CommandPopup {
    fn render_ref(&self, area: Rect, buf: &mut Buffer) {
        let rows = self.rows_from_matches(self.filtered());
        render_rows(
            area,
            buf,
            &rows,
            &self.state,
            MAX_POPUP_ROWS,
            strings().no_matches,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::slash_command::SlashKind;

    fn commands() -> Vec<SlashCommand> {
        let core = |name: &str, aliases: &[&str]| SlashCommand {
            name: name.to_string(),
            description: format!("{name} it"),
            aliases: aliases.iter().map(|a| a.to_string()).collect(),
            kind: SlashKind::Core,
        };
        vec![core("role", &[]), core("resume", &[]), core("session", &["sessions"])]
    }

    #[test]
    fn mentions_keep_the_manifest_order_and_stay_out_of_slash_commands() {
        let manifest = serde_json::json!({"mentions":["@skill:docs", "@mcp-skill:browser", "@file:lib.rs"]});
        let mut popup = CommandPopup::new(crate::slash_command::from_manifest(&manifest));
        popup.on_composer_text_change("@".into());
        assert_eq!(popup.filtered_items().len(), 3);
        assert_eq!(popup.selected_item().unwrap().name, "@skill:docs");
        popup.on_composer_text_change("@mcp".into());
        assert_eq!(popup.selected_item().unwrap().name, "@mcp-skill:browser");
        popup.on_composer_text_change("/".into());
        assert!(popup.filtered_items().iter().all(|i| !popup.commands[*i].name.starts_with('@')));
    }

    #[test]
    fn a_bare_slash_lists_every_command_in_order() {
        let mut popup = CommandPopup::new(commands());
        popup.on_composer_text_change("/".to_string());
        assert_eq!(popup.filtered_items(), [0, 1, 2]);
        assert_eq!(popup.selected_item().map(|c| c.name), Some("role".into()));
    }

    #[test]
    fn typing_narrows_the_list_and_an_exact_name_is_selected() {
        let mut popup = CommandPopup::new(commands());
        popup.on_composer_text_change("/res".to_string());
        assert_eq!(popup.selected_item().map(|c| c.name), Some("resume".into()));
        popup.on_composer_text_change("/role coder".to_string());
        assert_eq!(popup.selected_item().map(|c| c.name), Some("role".into()));
    }

    #[test]
    fn an_alias_finds_its_command() {
        let mut popup = CommandPopup::new(commands());
        popup.on_composer_text_change("/sessions".to_string());
        assert!(popup.filtered_items().contains(&2));
    }
}
