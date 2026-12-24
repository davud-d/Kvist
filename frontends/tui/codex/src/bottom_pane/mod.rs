//! Bottom pane: shows the ChatComposer or a BottomPaneView, if one is active.
// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/mod.rs (rust-v0.57.0),
// Apache-2.0. Modified for Kvist: views are the core's dialogs (input_request,
// docs/UI_API.md §7) and carry their request id so the core can close them;
// no file search, images, custom prompts or Codex approval requests.

use crate::app_event_sender::AppEventSender;
use crate::bottom_pane::queued_user_messages::QueuedUserMessages;
use crate::render::renderable::FlexRenderable;
use crate::render::renderable::Renderable;
use crate::render::renderable::RenderableItem;
use crate::slash_command::SlashCommand;
use crate::tui::FrameRequester;
pub(crate) use bottom_pane_view::BottomPaneView;
use crossterm::event::KeyCode;
use crossterm::event::KeyEvent;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use std::time::Duration;

mod aside_view;
mod bottom_pane_view;
mod chat_composer;
mod chat_composer_history;
mod command_popup;
pub mod custom_prompt_view;
mod footer;
mod list_selection_view;
pub(crate) use list_selection_view::SelectionViewParams;
mod paste_burst;
pub mod popup_consts;
mod queued_user_messages;
mod scroll_state;
mod selection_popup_common;
pub(crate) mod status_line_style;
mod textarea;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum CancellationEvent {
    Handled,
    NotHandled,
}

pub(crate) use chat_composer::ChatComposer;
pub(crate) use chat_composer::InputResult;

use crate::status_indicator_widget::StatusIndicatorWidget;
pub(crate) use list_selection_view::ListSelectionView;
pub(crate) use list_selection_view::SelectionAction;
pub(crate) use list_selection_view::SelectionItem;

/// Pane displayed in the lower half of the chat UI.
pub(crate) struct BottomPane {
    /// Composer is retained even when a BottomPaneView is displayed so the
    /// input state is retained when the view is closed.
    composer: ChatComposer,

    /// Stack of views displayed instead of the composer (e.g. popups/modals).
    view_stack: Vec<Box<dyn BottomPaneView>>,

    app_event_tx: AppEventSender,
    frame_requester: FrameRequester,

    has_input_focus: bool,
    is_task_running: bool,
    ctrl_c_quit_hint: bool,

    /// Inline status indicator shown above the composer while a task is running.
    status: Option<StatusIndicatorWidget>,
    /// Queued user messages to show above the composer while a turn is running.
    queued_user_messages: QueuedUserMessages,
    context_window_percent: Option<i64>,

    /// The `/btw` panel: shown in the composer's place, under any view of the stack.
    pub(crate) aside: aside_view::AsideView,
}

pub(crate) struct BottomPaneParams {
    pub(crate) app_event_tx: AppEventSender,
    pub(crate) frame_requester: FrameRequester,
    pub(crate) has_input_focus: bool,
    pub(crate) enhanced_keys_supported: bool,
    pub(crate) placeholder_text: String,
    pub(crate) disable_paste_burst: bool,
    /// The full-screen mode: the conversation scrolls in place.
    pub(crate) scrolls_in_place: bool,
}

impl BottomPane {
    pub fn new(params: BottomPaneParams) -> Self {
        let enhanced_keys_supported = params.enhanced_keys_supported;
        let mut composer = ChatComposer::new(
            params.has_input_focus,
            params.app_event_tx.clone(),
            enhanced_keys_supported,
            params.placeholder_text,
            params.disable_paste_burst,
        );
        composer.set_scrolls_in_place(params.scrolls_in_place);
        let aside = aside_view::AsideView::new(params.app_event_tx.clone(), params.frame_requester.clone());
        Self {
            aside,
            composer,
            view_stack: Vec::new(),
            app_event_tx: params.app_event_tx,
            frame_requester: params.frame_requester,
            has_input_focus: params.has_input_focus,
            is_task_running: false,
            ctrl_c_quit_hint: false,
            status: None,
            queued_user_messages: QueuedUserMessages::new(),
            context_window_percent: None,
        }
    }

    pub fn status_widget(&self) -> Option<&StatusIndicatorWidget> {
        self.status.as_ref()
    }

    fn active_view(&self) -> Option<&dyn BottomPaneView> {
        self.view_stack.last().map(std::convert::AsRef::as_ref)
    }

    fn push_view(&mut self, view: Box<dyn BottomPaneView>) {
        self.view_stack.push(view);
        self.request_redraw();
    }

    /// Forward a key event to the active view or the composer.
    pub fn handle_key_event(&mut self, key_event: KeyEvent) -> InputResult {
        // If a modal/view is active, handle it here; otherwise forward to composer.
        if let Some(view) = self.view_stack.last_mut() {
            if key_event.code == KeyCode::Esc
                && matches!(view.on_ctrl_c(), CancellationEvent::Handled)
                && view.is_complete()
            {
                self.view_stack.pop();
                self.on_active_view_complete();
            } else {
                view.handle_key_event(key_event);
                if view.is_complete() {
                    self.view_stack.clear();
                    self.on_active_view_complete();
                }
            }
            self.request_redraw();
            InputResult::None
        } else if self.aside.is_open() {
            // Its keys stop here: Esc closes the panel, not the turn.
            self.aside.handle_key_event(key_event);
            self.sync_interrupt_hint();
            InputResult::None
        } else {
            // If a task is running and a status line is visible, allow Esc to
            // send an interrupt even while the composer has focus.
            if matches!(key_event.code, crossterm::event::KeyCode::Esc)
                && self.is_task_running
                && let Some(status) = &self.status
            {
                // Send Op::Interrupt
                status.interrupt();
                self.request_redraw();
                return InputResult::None;
            }
            let (input_result, needs_redraw) = self.composer.handle_key_event(key_event);
            if needs_redraw {
                self.request_redraw();
            }
            if self.composer.is_in_paste_burst() {
                self.request_redraw_in(ChatComposer::recommended_paste_flush_delay());
            }
            input_result
        }
    }

    /// Handle Ctrl-C in the bottom pane. If a modal view is active it gets a
    /// chance to consume the event (e.g. to dismiss itself).
    pub(crate) fn on_ctrl_c(&mut self) -> CancellationEvent {
        if let Some(view) = self.view_stack.last_mut() {
            let event = view.on_ctrl_c();
            if matches!(event, CancellationEvent::Handled) {
                if view.is_complete() {
                    self.view_stack.pop();
                    self.on_active_view_complete();
                }
                self.show_ctrl_c_quit_hint();
            }
            event
        } else if self.aside.is_open() {
            self.aside.close();
            self.sync_interrupt_hint();
            CancellationEvent::Handled
        } else if self.composer_is_empty() {
            CancellationEvent::NotHandled
        } else {
            self.view_stack.pop();
            self.clear_composer_for_ctrl_c();
            self.show_ctrl_c_quit_hint();
            CancellationEvent::Handled
        }
    }

    pub fn handle_paste(&mut self, pasted: String) {
        if let Some(view) = self.view_stack.last_mut() {
            let needs_redraw = view.handle_paste(pasted);
            if view.is_complete() {
                self.on_active_view_complete();
            }
            if needs_redraw {
                self.request_redraw();
            }
        } else if !self.aside.is_open() {
            let needs_redraw = self.composer.handle_paste(pasted);
            if needs_redraw {
                self.request_redraw();
            }
        }
    }

    pub(crate) fn clear_composer_for_ctrl_c(&mut self) {
        self.composer.clear_for_ctrl_c();
        self.request_redraw();
    }

    /// Update the animated header shown to the left of the brackets in the
    /// status indicator (defaults to "Working"). No-ops if the status
    /// indicator is not active.
    pub(crate) fn update_status_header(&mut self, header: String) {
        if let Some(status) = self.status.as_mut() {
            status.update_header(header);
            self.request_redraw();
        }
    }

    pub(crate) fn show_ctrl_c_quit_hint(&mut self) {
        self.ctrl_c_quit_hint = true;
        self.composer
            .set_ctrl_c_quit_hint(true, self.has_input_focus);
        self.request_redraw();
    }

    pub(crate) fn clear_ctrl_c_quit_hint(&mut self) {
        if self.ctrl_c_quit_hint {
            self.ctrl_c_quit_hint = false;
            self.composer
                .set_ctrl_c_quit_hint(false, self.has_input_focus);
            self.request_redraw();
        }
    }

    pub(crate) fn ctrl_c_quit_hint_visible(&self) -> bool {
        self.ctrl_c_quit_hint
    }

    pub fn set_task_running(&mut self, running: bool) {
        self.is_task_running = running;
        self.composer.set_task_running(running);

        if running {
            if self.status.is_none() {
                self.status = Some(StatusIndicatorWidget::new(
                    self.app_event_tx.clone(),
                    self.frame_requester.clone(),
                ));
            }
            self.sync_interrupt_hint();
            self.request_redraw();
        } else {
            // Hide the status indicator when a task completes, but keep other modal views.
            self.hide_status_indicator();
        }
    }

    /// Hide the status indicator while leaving task-running state untouched.
    pub(crate) fn hide_status_indicator(&mut self) {
        if self.status.take().is_some() {
            self.request_redraw();
        }
    }

    /// "esc to interrupt" is not offered while Esc closes the `/btw` panel.
    pub(crate) fn sync_interrupt_hint(&mut self) {
        let visible = !self.aside.is_open();
        if let Some(status) = self.status.as_mut() {
            status.set_interrupt_hint_visible(visible);
            self.request_redraw();
        }
    }

    /// `/btw <question>`.
    pub(crate) fn ask_aside(&mut self, question: &str) {
        self.aside.ask(question);
        self.sync_interrupt_hint();
    }

    /// See `AsideView::take`.
    pub(crate) fn take_aside_event(&mut self, event: &serde_json::Value) -> Option<Option<String>> {
        let notice = self.aside.take(event)?;
        self.sync_interrupt_hint();
        Some(notice)
    }

    /// The panel has the keyboard: it is open and no view stands over it.
    pub(crate) fn aside_has_keys(&self) -> bool {
        self.view_stack.is_empty() && self.aside.is_open()
    }

    pub(crate) fn fill_composer(&mut self, text: &str) {
        self.composer.fill(text);
        self.request_redraw();
    }

    pub(crate) fn set_context_window_percent(&mut self, percent: Option<i64>) {
        if self.context_window_percent == percent {
            return;
        }

        self.context_window_percent = percent;
        self.composer.set_context_window_percent(percent);
        self.request_redraw();
    }

    /// Show a generic list selection view with the provided items.
    pub(crate) fn show_selection_view(&mut self, params: list_selection_view::SelectionViewParams) {
        let view = list_selection_view::ListSelectionView::new(params, self.app_event_tx.clone());
        self.push_view(Box::new(view));
    }

    /// Update the queued messages preview shown above the composer.
    pub(crate) fn set_queued_user_messages(&mut self, queued: Vec<String>) {
        self.queued_user_messages.messages = queued;
        self.request_redraw();
    }

    /// The footer's status line (model, folder, session).
    pub(crate) fn set_status_line(&mut self, line: Option<ratatui::text::Line<'static>>) {
        self.composer.set_status_line(line);
        self.request_redraw();
    }

    /// Columns the pet takes at the right of the input.
    pub(crate) fn set_right_reserve(&mut self, columns: u16) {
        self.composer.set_right_reserve(columns);
    }

    /// Nothing covers the input: no dialog and no command popup, as Codex
    /// wants before it shows its pet.
    pub(crate) fn no_modal_or_popup_active(&self) -> bool {
        self.active_view().is_none() && !self.aside.is_open() && !self.composer.popup_active()
    }

    /// Whether the arrow to the left has nothing to do here: an empty input, or a dialog one only chooses in.
    pub(crate) fn left_is_free(&self) -> bool {
        match self.active_view() {
            Some(view) => !view.uses_left(),
            None => self.no_modal_or_popup_active() && self.composer.is_empty(),
        }
    }

    /// The commands offered after `/`.
    pub(crate) fn set_commands(&mut self, commands: Vec<SlashCommand>) {
        self.composer.set_commands(commands);
        self.request_redraw();
    }

    /// Remove the dialogs of a request the core closed (`input_closed`).
    pub(crate) fn close_request(&mut self, request_id: &str) {
        let before = self.view_stack.len();
        self.view_stack.retain(|view| view.request_id() != Some(request_id));
        if self.view_stack.len() != before {
            self.on_active_view_complete();
            self.request_redraw();
        }
    }

    pub(crate) fn composer_is_empty(&self) -> bool {
        self.composer.is_empty()
    }

    /// A dialog of the core: the status timer pauses while it waits for the person.
    pub(crate) fn push_dialog(&mut self, view: Box<dyn BottomPaneView>) {
        self.pause_status_timer_for_modal();
        self.push_view(view);
    }

    fn on_active_view_complete(&mut self) {
        self.resume_status_timer_after_modal();
    }

    fn pause_status_timer_for_modal(&mut self) {
        if let Some(status) = self.status.as_mut() {
            status.pause_timer();
        }
    }

    fn resume_status_timer_after_modal(&mut self) {
        if let Some(status) = self.status.as_mut() {
            status.resume_timer();
        }
    }

    /// Height (terminal rows) required by the current bottom pane.
    pub(crate) fn request_redraw(&self) {
        self.frame_requester.schedule_frame();
    }

    pub(crate) fn request_redraw_in(&self, dur: Duration) {
        self.frame_requester.schedule_frame_in(dur);
    }

    // --- History helpers ---

    pub(crate) fn set_persistent_history(&mut self, entries: Vec<String>) {
        self.composer.set_persistent_history(entries);
    }

    pub(crate) fn flush_paste_burst_if_due(&mut self) -> bool {
        self.composer.flush_paste_burst_if_due()
    }

    pub(crate) fn is_in_paste_burst(&self) -> bool {
        self.composer.is_in_paste_burst()
    }

    fn as_renderable(&'_ self) -> RenderableItem<'_> {
        if let Some(view) = self.active_view() {
            RenderableItem::Borrowed(view)
        } else {
            let mut flex = FlexRenderable::new();
            if let Some(status) = &self.status {
                flex.push(0, RenderableItem::Borrowed(status));
            }
            flex.push(1, RenderableItem::Borrowed(&self.queued_user_messages));
            if self.status.is_some() || !self.queued_user_messages.messages.is_empty() {
                flex.push(0, RenderableItem::Owned("".into()));
            }
            let mut flex2 = FlexRenderable::new();
            flex2.push(1, RenderableItem::Owned(flex.into()));
            let input: &dyn Renderable = if self.aside.is_open() { &self.aside } else { &self.composer };
            flex2.push(0, RenderableItem::Borrowed(input));
            RenderableItem::Owned(Box::new(flex2))
        }
    }
}

impl Renderable for BottomPane {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        self.as_renderable().render(area, buf);
    }
    fn desired_height(&self, width: u16) -> u16 {
        self.as_renderable().desired_height(width)
    }
    fn cursor_pos(&self, area: Rect) -> Option<(u16, u16)> {
        self.as_renderable().cursor_pos(area)
    }
}

