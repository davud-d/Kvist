use crate::{
    editor::History,
    glass::{self, Rect},
    pill::{self, Source},
    scene::{BLINK, Mode, Phase, RADIUS, Scene, Sign, State, Thought, Tween, height, text},
};
use gtk::{
    cairo::{self, Context},
    gdk::{self, prelude::*},
    gdk_pixbuf::Pixbuf,
    glib::{self, Propagation},
    pango::{self, Layout},
    prelude::*,
};
use serde_json::json;
use std::{
    cell::{Cell, RefCell},
    io::Write,
    process::ChildStdin,
    rc::Rc,
    time::Instant,
};

/// A consent counts only once its question has stood on screen this long: it
/// appears under a pointer that was busy with the person's own window.
const CONSENT_AFTER: f64 = 0.5;

/// Where the text of an open question and answer starts, and the answer's foot.
const HEAD_ASK: f64 = 22.;
const HEAD_NOTE: f64 = 52.;
const FOOT_NOTE: f64 = 20.;

#[derive(Default)]
struct View {
    state: State,
    glass: Option<Pixbuf>,
    preview: Option<Pixbuf>,
    width: i32,
    height: i32,
    w: Tween,
    h: Tween,
    blink: u64,
    head_fade: Tween,
    head_key: Option<(Mode, Source, String)>,
    body_fade: Tween,
    body_key: (Mode, bool, u64, String),
    card: Vec<(f64, Layout)>,
    note_id: u64,
    note_left: f64,
    ticked: f64,
    /// The time of the frame whose shape the window has.
    at: f64,
    asked_at: f64,
    thinking_since: f64,
    /// The pointer moved since this answer opened: resting there is not reading.
    moved: bool,
    thought: Thought,
    hover: &'static str,
    cursor: &'static str,
    pressed: &'static str,
    hits: Vec<(&'static str, Rect)>,
    scroll: f64,
    overflow: f64,
    menu: bool,
    expanded: bool,
    roomy: bool,
    body: Option<Layout>,
    steps: Vec<(Layout, Layout)>,
    steps_label: Option<Layout>,
    thought_at: usize,
    heading: Option<Layout>,
    input_h: i32,
    line: i32,
    has_text: bool,
    shape: (i32, i32, i32),
}

/// Relative to the card's left edge and the top of the button block, whose
/// height includes the edge below.
struct Buttons {
    yes: Rect,
    no: Rect,
    height: f64,
    /// The card width that holds both captions side by side.
    wanted: f64,
}

pub struct Panel {
    win: gtk::Window,
    fixed: gtk::Fixed,
    editor: gtk::TextView,
    field: gtk::ScrolledWindow,
    history: RefCell<History>,
    pipe: RefCell<ChildStdin>,
    view: RefCell<View>,
    boot: Instant,
    seat: gdk::Seat,
    cursor_default: Option<gdk::Cursor>,
    cursor_pointer: Option<gdk::Cursor>,
    cursor_text: Option<gdk::Cursor>,
    last_raise: Cell<Instant>,
    grabbed: Cell<bool>,
    dirty: Cell<bool>,
}

impl Panel {
    pub fn new(pipe: ChildStdin) -> Rc<Self> {
        let win = gtk::Window::new(gtk::WindowType::Popup);
        win.set_title("Kvist Dive");
        win.set_decorated(false);
        win.set_app_paintable(true);
        win.set_resizable(false);
        let screen = gdk::Screen::default().unwrap();
        // GTK's delayed caret scroll competes with the growing field.
        gtk::Settings::default()
            .unwrap()
            .set_gtk_enable_animations(false);
        // Opaque 24-bit RGB prevents picom from running dual_kawase blur over our
        // pre-frosted backdrop and triggering partial-damage cursor artifacts.
        if let Some(visual) = screen.system_visual() {
            win.set_visual(Some(&visual));
        }
        win.set_type_hint(gdk::WindowTypeHint::Splashscreen);
        win.set_keep_above(true);
        win.stick();
        win.add_events(
            gdk::EventMask::BUTTON_PRESS_MASK
                | gdk::EventMask::BUTTON_RELEASE_MASK
                | gdk::EventMask::POINTER_MOTION_MASK
                | gdk::EventMask::SCROLL_MASK
                | gdk::EventMask::LEAVE_NOTIFY_MASK,
        );
        let style = gtk::CssProvider::new();
        style
            .load_from_data(
                br#"
            window, fixed, textview, textview text, scrolledwindow {
                background: transparent; border: none; box-shadow: none;
                padding: 0; margin: 0; text-shadow: none;
            }
            textview, textview text {
                font: 19px "Inter", "Noto Sans", sans-serif;
                color: #fffefa; caret-color: #fffefa;
                -GtkWidget-cursor-aspect-ratio: 0.072;
            }
            textview text selection { background: rgba(145,186,255,0.46); color: white; }
        "#,
            )
            .unwrap();
        gtk::StyleContext::add_provider_for_screen(
            &screen,
            &style,
            gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
        let fixed = gtk::Fixed::new();
        win.add(&fixed);
        let editor = gtk::TextView::new();
        editor.set_wrap_mode(gtk::WrapMode::WordChar);
        editor.set_accepts_tab(false);
        // Together these give 19 px text its 1.45 line.
        editor.set_pixels_inside_wrap(4);
        editor.set_pixels_above_lines(2);
        editor.set_pixels_below_lines(2);
        let field = gtk::ScrolledWindow::new(gtk::Adjustment::NONE, gtk::Adjustment::NONE);
        field.set_policy(gtk::PolicyType::Never, gtk::PolicyType::External);
        field.add(&editor);
        fixed.put(&field, 0, 0);
        fixed.show();
        editor.show();
        // Vertical hinting stretches 13 px letters to the height of 15 px ones.
        let mut font = screen
            .font_options()
            .or_else(|| cairo::FontOptions::new().ok())
            .unwrap();
        font.set_hint_style(cairo::HintStyle::None);
        font.set_hint_metrics(cairo::HintMetrics::On);
        win.set_font_options(Some(&font));
        editor.set_font_options(Some(&font));
        let display = win.display();
        let seat = display.default_seat().unwrap();
        let cursor_default = gdk::Cursor::from_name(&display, "default")
            .or_else(|| gdk::Cursor::for_display(&display, gdk::CursorType::LeftPtr));
        let cursor_pointer = gdk::Cursor::from_name(&display, "pointer")
            .or_else(|| gdk::Cursor::for_display(&display, gdk::CursorType::Hand2));
        let cursor_text = gdk::Cursor::from_name(&display, "text")
            .or_else(|| gdk::Cursor::for_display(&display, gdk::CursorType::Xterm));
        let now = Instant::now();
        let ui = Rc::new(Self {
            win,
            fixed,
            editor,
            field,
            history: RefCell::default(),
            pipe: RefCell::new(pipe),
            view: RefCell::default(),
            boot: now,
            seat,
            cursor_default,
            cursor_pointer,
            cursor_text,
            last_raise: Cell::new(now),
            grabbed: Cell::new(false),
            dirty: Cell::new(true),
        });
        ui.bind();
        ui
    }

    fn bind(self: &Rc<Self>) {
        let ui = self.clone();
        self.win.connect_draw(move |_, c| {
            ui.draw(c);
            Propagation::Stop
        });
        let ui = self.clone();
        self.win.add_tick_callback(move |_, _| {
            ui.tick();
            glib::ControlFlow::Continue
        });
        let ui = self.clone();
        self.editor
            .buffer()
            .unwrap()
            .connect_changed(move |_| ui.dirty.set(true));
        let ui = self.clone();
        self.editor
            .buffer()
            .unwrap()
            .connect_begin_user_action(move |buffer| {
                ui.history.borrow_mut().remember(buffer);
            });
        let ui = self.clone();
        self.field
            .vadjustment()
            .connect_value_changed(move |_| ui.win.queue_draw());
        let ui = self.clone();
        self.editor.connect_scroll_event(move |_, event| {
            let adj = ui.field.vadjustment();
            if adj.upper() <= adj.page_size() + 1. {
                return Propagation::Proceed;
            }
            let dy = match event.direction() {
                gdk::ScrollDirection::Up => -2.,
                gdk::ScrollDirection::Down => 2.,
                _ => event.delta().1,
            };
            adj.set_value(adj.value() + dy * ui.view.borrow().line as f64);
            Propagation::Stop
        });
        let ui = self.clone();
        self.win.connect_key_press_event(move |_, e| ui.key(e));
        let ui = self.clone();
        self.win.connect_button_press_event(move |_, event| {
            if event.button() == 3 {
                ui.menu();
                return Propagation::Stop;
            }
            let (x, y) = event.position();
            // A double click also reports each of its presses on its own.
            if event.button() == 1 && event.event_type() == gdk::EventType::ButtonPress {
                ui.press(x, y);
            }
            Propagation::Proceed
        });
        let ui = self.clone();
        self.win.connect_button_release_event(move |_, event| {
            if event.button() == 1 {
                let (x, y) = event.position();
                ui.click(x, y);
            }
            Propagation::Proceed
        });
        let ui = self.clone();
        self.win.connect_motion_notify_event(move |_, e| {
            let (x, y) = e.position();
            if let Ok(mut v) = ui.view.try_borrow_mut() {
                v.moved = true;
            }
            ui.hover(x, y);
            Propagation::Proceed
        });
        let ui = self.clone();
        self.win.connect_leave_notify_event(move |_, _| {
            ui.hover(-1., -1.);
            Propagation::Proceed
        });
        let ui = self.clone();
        self.win.connect_scroll_event(move |_, e| {
            let mut v = ui.view.borrow_mut();
            let delta = match e.direction() {
                gdk::ScrollDirection::Up => -47.,
                gdk::ScrollDirection::Down => 47.,
                _ => e.delta().1 * 35.,
            };
            v.scroll = (v.scroll
                + if v.state.mode == Mode::Busy {
                    -delta
                } else {
                    delta
                })
            .clamp(0., v.overflow);
            ui.win.queue_draw();
            Propagation::Stop
        });
        let ui = self.clone();
        self.editor.connect_button_press_event(move |_, e| {
            if e.button() == 3 {
                ui.menu();
                Propagation::Stop
            } else {
                Propagation::Proceed
            }
        });
    }

    fn now(&self) -> f64 {
        self.boot.elapsed().as_secs_f64()
    }

    fn send(&self, op: &str, mut args: serde_json::Value) {
        let v = self.view.borrow();
        args["op"] = json!(op);
        args["generation"] = json!(v.state.generation);
        args["request"] = json!(&v.state.request);
        if writeln!(self.pipe.borrow_mut(), "{args}").is_err() {
            self.win.hide();
        }
    }

    pub fn toggle(&self) {
        let v = self.view.borrow();
        if !v.state.modal() {
            self.send("open", json!({}));
        } else if (v.state.pinned || v.state.session) && !v.state.deciding() {
            self.send("fold", json!({}));
        }
    }

    fn menu(&self) {
        let mut v = self.view.borrow_mut();
        if v.state.mode != Mode::Entry {
            return;
        }
        v.menu = !v.menu;
        self.dirty.set(true);
    }

    fn input(&self) -> String {
        let buf = self.editor.buffer().unwrap();
        let (a, b) = buf.bounds();
        buf.text(&a, &b, true).unwrap_or_default().to_string()
    }

    fn submit(&self) {
        let text = self.input();
        if !text.trim().is_empty() {
            self.send("submit", json!({"text":text}));
        }
    }

    fn key(&self, e: &gdk::EventKey) -> Propagation {
        use gdk::{
            ModifierType as Mods,
            keys::constants::{Escape, KP_Enter, Return, comma, g, space},
        };
        let key = e.keyval();
        let ctrl = e.state().contains(Mods::CONTROL_MASK);
        let mode = self.view.borrow().state.mode;
        if key == Escape {
            self.send("stop", json!({}));
        } else if key == space && e.state().intersects(Mods::MOD4_MASK | Mods::SUPER_MASK) {
            self.toggle();
        } else if key == comma && ctrl {
            self.menu();
        } else if key == g && ctrl {
            self.send("grid", json!({}));
        } else if ctrl
            && self.view.borrow().state.editing()
            && matches!(
                key,
                gdk::keys::constants::z | gdk::keys::constants::Z | gdk::keys::constants::y
            )
        {
            let redo = key == gdk::keys::constants::y || e.state().contains(Mods::SHIFT_MASK);
            let buf = self.editor.buffer().unwrap();
            self.history.borrow_mut().restore(&buf, redo);
            let mut at = buf.iter_at_offset(buf.cursor_position());
            self.editor.scroll_to_iter(&mut at, 0., false, 0., 0.);
        } else if key == Return || key == KP_Enter {
            if ctrl && mode == Mode::Review {
                self.send("execute", json!({}));
            } else if self.view.borrow().state.editing() {
                if e.state().contains(Mods::SHIFT_MASK) {
                    let buf = self.editor.buffer().unwrap();
                    buf.begin_user_action();
                    buf.delete_selection(true, true);
                    buf.insert_at_cursor("\n");
                    buf.end_user_action();
                } else if !ctrl {
                    self.submit();
                }
            }
        } else if self.view.borrow().state.editing() {
            return Propagation::Proceed;
        }
        Propagation::Stop
    }

    fn press(&self, x: f64, y: f64) {
        let now = self.now();
        let mut v = self.view.borrow_mut();
        let op = hit(&v, x, y).0;
        if op == "allow" && now - v.asked_at < CONSENT_AFTER {
            return;
        }
        v.pressed = op;
        self.win.queue_draw();
        drop(v);
        // Stopping does not wait for the release: the pill may move or change
        // under the pointer in between.
        if op == "stop" {
            self.send("stop", json!({}));
        }
    }

    fn click(&self, x: f64, y: f64) {
        let mut v = self.view.borrow_mut();
        let (op, b) = hit(&v, x, y);
        let pressed = std::mem::take(&mut v.pressed);
        self.win.queue_draw();
        if op != pressed || op.is_empty() || op == "stop" {
            return;
        }
        let ask = v.state.ask.as_ref().map(|ask| ask.id.clone());
        v.menu = false;
        if op == "steps" {
            v.expanded = !v.expanded;
            self.dirty.set(true);
            return;
        }
        drop(v);
        match op {
            "submit" => self.submit(),
            "allow" | "deny" => self.send("answer", json!({"id":ask,"yes":op == "allow"})),
            "point" => self.send(op, json!({"x":(x-b.x)/b.w,"y":(y-b.y)/b.h})),
            _ => self.send(op, json!({})),
        }
    }

    fn hover(&self, x: f64, y: f64) {
        let Ok(mut v) = self.view.try_borrow_mut() else {
            return;
        };
        let op = hit(&v, x, y).0;
        let in_editor = if v.state.editing() {
            let bottom = composer_height(&v);
            let top = (v.h.goal() - bottom).max(0.) + 26.;
            x >= 48. && x <= (v.width - 92) as f64 && y >= top && y <= top + bottom
        } else {
            false
        };
        let want = if !op.is_empty() {
            "pointer"
        } else if in_editor {
            "text"
        } else {
            "default"
        };
        if v.cursor != want {
            v.cursor = want;
            let cur = match want {
                "pointer" => self.cursor_pointer.as_ref(),
                "text" => self.cursor_text.as_ref(),
                _ => self.cursor_default.as_ref(),
            };
            if let Some(w) = self.win.window() {
                w.set_cursor(cur);
            }
            if let Some(tw) =
                gtk::prelude::TextViewExt::window(&self.editor, gtk::TextWindowType::Text)
            {
                tw.set_cursor(cur);
            }
        }
        if v.hover == op {
            return;
        }
        v.hover = op;
        self.win.queue_draw();
    }

    pub fn restack(&self, immediate: bool) {
        if self.view.borrow().state.mode == Mode::Hidden {
            return;
        }
        if !immediate && self.last_raise.get().elapsed().as_millis() < 80 {
            return;
        }
        if let Some(w) = self.win.window() {
            w.raise();
            self.last_raise.set(Instant::now());
        }
    }

    fn lock(&self) {
        if self.grabbed.get() {
            return;
        }
        let Some(window) = self.win.window() else {
            return;
        };
        let caps = gdk::SeatCapabilities::KEYBOARD | gdk::SeatCapabilities::POINTER;
        if self.seat.grab(&window, caps, true, None, None, None) == gdk::GrabStatus::Success {
            self.grabbed.set(true);
            self.editor.grab_focus();
        }
    }
    fn unlock(&self) {
        if self.grabbed.replace(false) {
            self.seat.ungrab();
            self.win.display().sync();
        }
    }

    fn position(&self, v: &mut View) {
        let (px, py) = self
            .seat
            .pointer()
            .map(|p| {
                let (_, x, y) = p.position();
                (x, y)
            })
            .unwrap_or((0, 0));
        let display = self.win.display();
        let Some(mon) = display
            .monitor_at_point(px, py)
            .or_else(|| display.primary_monitor())
            .or_else(|| display.monitor(0))
        else {
            return;
        };
        let monitor = mon.geometry();
        let work = mon.workarea();
        let top_inset = (work.y() - monitor.y()).clamp(0, 64);
        v.width = monitor.width().min(688);
        v.height = monitor.height().min(526).min(monitor.height() / 2 + 58);
        let x = monitor.x() + (monitor.width() - v.width) / 2;
        let y = monitor.y()
            + if v.state.mode == Mode::Pill {
                (top_inset - 14).max(0)
            } else {
                (monitor.height() / 2 - 58)
                    .max(top_inset)
                    .min(monitor.height() - v.height)
            };
        v.glass = glass::backdrop(x, y, v.width, v.height);
        self.win.move_(x, y);
        self.fixed.set_size_request(v.width, v.height);
        self.win.resize(v.width, v.height);
        // GtkWindow::resize schedules allocation for a later frame. Move the
        // X11 window now so the old panel cannot cover the next XTEST click.
        if let Some(native) = self.win.window() {
            native.move_resize(x, y, v.width, v.height);
        }
        v.shape = (0, 0, 0);
    }

    pub fn update(&self, state: State) {
        let now = self.now();
        let ticket = state.release;
        let mut v = self.view.borrow_mut();
        let old = v.state.mode;
        let mode = state.mode;
        let moved = state.desktop != v.state.desktop;
        let opening = old == Mode::Hidden || (old == Mode::Pill) != (mode == Mode::Pill) || moved;
        if v.state.reset != state.reset {
            *self.history.borrow_mut() = History::default();
            self.editor.buffer().unwrap().set_text("");
        }
        let asked = |s: &State| s.ask.as_ref().map(|ask| ask.id.clone());
        if opening || asked(&state) != asked(&v.state) {
            v.asked_at = now;
            v.moved = false;
        }
        if state.sign() == Sign::Thinking && (opening || v.state.sign() != Sign::Thinking) {
            v.thinking_since = now;
            v.blink = 0;
        }
        if state.note_id != v.note_id {
            v.moved = false;
            v.note_id = state.note_id;
            v.note_left = pill::read_time(&state.note);
            v.scroll = 0.;
        }
        if old != mode || state.request != v.state.request || asked(&state) != asked(&v.state) {
            v.hover = "";
            v.cursor = "default";
            v.pressed = "";
            // «Стоп» stays where it was until the next frame draws it again.
            let same = old == mode;
            v.hits.retain(|(op, _)| same && *op == "stop");
            v.menu = false;
            v.expanded = false;
            v.scroll = 0.;
            if let Some(w) = self.win.window() {
                w.set_cursor(self.cursor_default.as_ref());
            }
        }
        if state.grid != v.state.grid {
            v.preview = state.preview();
        }
        v.state = state;
        if !v.state.modal() {
            self.unlock();
        }
        if mode == Mode::Hidden {
            self.win.hide();
            v.roomy = false;
            self.field.hide();
            v.glass = None;
            v.thought = Thought::default();
        } else {
            if opening {
                // The new backdrop must not contain the panel it replaces.
                if old != Mode::Hidden {
                    self.win.hide();
                    self.unlock();
                    self.win.display().sync();
                }
                self.position(&mut v);
                v.thought = Thought::default();
            }
            self.layout(&mut v, now, opening);
            if opening {
                self.win.realize();
                v.at = now;
                let (b, r) = Self::frame(&v);
                self.shape(&mut v, b, r);
                self.win.show();
                v.cursor = "default";
                let w = self.win.window().unwrap();
                w.set_cursor(self.cursor_default.as_ref());
                w.raise();
                self.last_raise.set(Instant::now());
            }
            if v.state.modal() {
                self.lock();
            }
            self.win.queue_draw();
        }
        drop(v);
        if ticket != 0 && mode == Mode::Pill {
            if opening {
                self.win.display().sync();
            }
            self.send("released", json!({"ticket":ticket}));
        }
    }

    fn tick(&self) {
        let now = self.now();
        let mut v = self.view.borrow_mut();
        if v.state.modal() {
            self.lock();
        }
        if v.state.editing() && v.input_h < v.line * 6 {
            let adj = self.field.vadjustment();
            if adj.value() > 0. {
                adj.set_value(0.);
            }
        }
        let passed = (now - std::mem::replace(&mut v.ticked, now)).min(0.1);
        // An answer is awaited by voice: the question stays until it comes.
        let awaited = v.state.phase == Phase::Asking;
        if reading(&v) && !awaited && !(v.moved && self.pointed(&v)) {
            v.note_left -= passed;
            if v.note_left <= 0. {
                v.scroll = 0.;
                self.dirty.set(true);
            }
        }
        if self.dirty.replace(false) {
            self.layout(&mut v, now, false);
            self.win.queue_draw();
        }
        if v.state.editing() && (v.h.running(now) || v.shape.1 != v.h.value(now).round() as i32) {
            self.place_editor(&v, now);
        }
        // A few frames past the end: the scrollbar waits for a still card, and
        // picom can miss the damage that comes with the last shape change.
        let settling = now - 0.1;
        let animating = v.w.running(settling)
            || v.h.running(settling)
            || v.head_fade.running(settling)
            || v.body_fade.running(settling)
            || v.thought.extent.running(now)
            || v.shape.0 != v.w.value(now).round() as i32
            || v.shape.1 != v.h.value(now).round() as i32;
        let signed = matches!(v.state.mode, Mode::Busy | Mode::Pill);
        let blink = ((now - v.thinking_since) / BLINK) as u64;
        let blinked = signed && v.state.sign() == Sign::Thinking && blink != v.blink;
        if animating || blinked {
            v.blink = blink;
            // The window takes the new shape before GTK starts to paint the
            // frame, or the picture trails the shape by one frame.
            v.at = now;
            let (frame, r) = Self::frame(&v);
            self.shape(&mut v, frame, r);
            self.win.queue_draw();
        }
    }

    fn pointed(&self, v: &View) -> bool {
        let Some((window, pointer)) = self.win.window().zip(self.seat.pointer()) else {
            return false;
        };
        let (_, x, y, _) = window.device_position(&pointer);
        Self::frame(v).0.contains(x as f64, y as f64)
    }

    fn place_editor(&self, v: &View, now: f64) {
        let bottom = composer_height(v);
        let pos = (v.h.value(now) - bottom).max(0.) + 26. + (60. - v.line as f64) / 2.;
        self.fixed.move_(&self.field, 48, pos.round() as i32);
    }

    fn measure_input(&self, v: &mut View) {
        if !v.state.editing() {
            self.field.hide();
            v.input_h = 0;
            return;
        }
        let input = self.input();
        v.has_text = !input.trim().is_empty();
        let width = v.width - 48 - 92;
        let l = self.editor.create_pango_layout(Some(&input));
        l.set_width((width - 2) * pango::SCALE);
        l.set_wrap(pango::WrapMode::WordChar);
        l.set_spacing(4 * pango::SCALE);
        let line = self.editor.create_pango_layout(Some("Aя")).pixel_size().1 + 4;
        v.line = line;
        v.input_h = (l.pixel_size().1 + 4).clamp(line, line * 6);
        self.field.set_size_request(width, v.input_h);
        self.field.show();
        self.editor.grab_focus();
    }

    fn layout(&self, v: &mut View, now: f64, opening: bool) {
        self.measure_input(v);
        let (width, goal) = if v.state.mode == Mode::Pill {
            self.pill_layout(v, now)
        } else {
            self.panel_layout(v, now)
        };
        let goal = goal.min((v.height - 52) as f64);
        if opening {
            v.w.snap(width - 8.);
            v.h.snap(goal);
        }
        v.w.set(width, now, 0.18);
        v.h.set(goal, now, 0.18);
        if v.state.editing() {
            self.place_editor(v, now);
        }
    }

    /// Text appears over 120 ms, only when it is a different thing to read.
    fn fade(v: &mut View, now: f64, source: Source, title: String) {
        let head = Some((v.state.mode, source, title));
        if v.head_key != head {
            v.head_key = head;
            v.head_fade.snap(0.);
            v.head_fade.set(1., now, 0.12);
        }
        let s = &v.state;
        let note = if reading(v) { s.note_id } else { 0 };
        let ask = s.ask.as_ref().map_or("", |ask| &ask.id).to_owned();
        let body = (s.mode, !s.body.trim().is_empty(), note, ask);
        if v.body_key != body {
            v.body_key = body;
            v.body_fade.snap(0.);
            v.body_fade.set(1., now, 0.12);
        }
    }

    fn pill_layout(&self, v: &mut View, now: f64) -> (f64, f64) {
        v.body = None;
        v.roomy = false;
        v.steps.clear();
        v.steps_label = None;
        v.thought = Thought::default();
        let s = &v.state;
        let max = 440_f64.min((v.width - 48) as f64);
        let ask = s.ask.as_ref().filter(|_| s.session);
        let note = reading(v).then(|| s.note.trim());
        let open = ask.is_some() || note.is_some();
        // Sign, gaps and the stop button around the text.
        let around = if open { 112. } else { 84. };
        let (source, heard, hearing) = pill::label(s);
        let plain = |content: &str| text(&self.win, content, 14., 0.96, true, 0.);
        let natural = |l: &Layout| l.pixel_size().0 as f64;
        // While the person speaks the pill keeps its full width: growing with
        // every word would carry «стоп» away from under the pointer.
        let mut width = if source == Source::Speech {
            max
        } else {
            (natural(&plain(&format!("{heard}{hearing}"))) + around).clamp(132., max)
        };
        if open {
            let mut needed = 0_f64;
            if let Some(ask) = ask {
                let title = text(&self.win, &ask.title, 16., 0.96, true, 0.);
                let body = text(&self.win, &ask.body, 13., 0.8, false, 0.);
                needed = (natural(&title) + around)
                    .max(natural(&body) + 48.)
                    .max(self.buttons(&ask.yes, &ask.no, max).wanted);
            } else if let Some(note) = note {
                needed = natural(&text(&self.win, note, 15., 0.96, false, 0.)) + 48.;
            }
            width = width.max(needed.min(max));
        }
        let inner = width - 48.;
        v.card.clear();
        if let Some(ask) = ask {
            if !ask.body.is_empty() {
                let body = text(&self.win, &ask.body, 13., 0.8, false, inner);
                v.card.push((0., body));
            }
        } else if let Some(note) = note {
            v.card
                .push((0., text(&self.win, note, 15., 0.96, false, inner)));
        }
        let room = width - around;
        let line = match source {
            // The question itself, whole: it is what the consent is about.
            _ if ask.is_some() => text(&self.win, &heard, 16., 0.96, true, room),
            Source::Speech => {
                let fits = |t: &str| natural(&plain(t)) <= room;
                let (heard, hearing) = pill::clip_start(&heard, &hearing, fits);
                let line = plain(&format!("{heard}{hearing}"));
                let attrs = line.attributes().unwrap();
                let mut tail = pango::AttrInt::new_foreground_alpha((0.66 * 65535.) as u16);
                tail.set_start_index(heard.len() as u32);
                attrs.change(tail);
                line.set_attributes(Some(&attrs));
                line
            }
            _ => {
                let line = plain(&heard);
                line.set_width(room as i32 * pango::SCALE);
                line.set_ellipsize(pango::EllipsizeMode::End);
                line
            }
        };
        let title_h = height(&line);
        v.heading = Some(line);
        let height = if !open {
            40.
        } else if let Some(ask) = v.state.ask.as_ref().filter(|_| v.state.session) {
            let body = if v.card.is_empty() {
                0.
            } else {
                8. + card_height(v)
            };
            let buttons = self.buttons(&ask.yes, &ask.no, width.round());
            HEAD_ASK + title_h + body + 12. + buttons.height
        } else {
            HEAD_NOTE + card_height(v) + FOOT_NOTE
        };
        let title = if source == Source::Status {
            heard
        } else {
            String::new()
        };
        Self::fade(v, now, source, title);
        (width, height)
    }

    /// The two buttons of a card: a row against its right edge, the whole row
    /// when little would be left of it, or one under another when the captions
    /// do not fit side by side. Consent is not asked with a cut-off caption.
    fn buttons(&self, yes: &str, no: &str, card: f64) -> Buttons {
        let width = |caption: &str| {
            let l = text(&self.win, caption, 14., 1., true, 0.);
            (l.pixel_size().0 as f64 + 40.).max(96.)
        };
        let (mut yes, mut no) = (width(yes), width(no));
        let wanted = yes + no + 8. + 28.;
        if wanted > card {
            return Buttons {
                yes: Rect::new(14., 0., card - 28., 36.),
                no: Rect::new(14., 44., card - 28., 36.),
                height: 94.,
                wanted,
            };
        }
        let slack = card - wanted;
        if slack < 24. {
            yes += (slack / 2.).ceil();
            no += (slack / 2.).floor();
        }
        let x = card - 14. - yes;
        Buttons {
            yes: Rect::new(x, 0., yes, 36.),
            no: Rect::new(x - 8. - no, 0., no, 36.),
            height: 50.,
            wanted,
        }
    }

    fn panel_layout(&self, v: &mut View, now: f64) -> (f64, f64) {
        v.card.clear();
        let s = &v.state;
        let mode = s.mode;
        let max_w = (v.width - 48) as f64;
        let inner = max_w - 48.;
        if s.deciding() || mode == Mode::Question {
            v.thought = Thought::default();
        }
        v.thought.update(&self.win, &s.thought, inner, now);
        v.roomy = mode == Mode::Busy
            && (v.roomy || !s.steps.is_empty() || !s.thought.is_empty() || !s.body.is_empty());
        let width = match mode {
            Mode::Busy if !v.roomy => 288_f64.min(max_w),
            _ => max_w,
        };
        let mut top = 0.;
        v.heading = None;
        if mode == Mode::Busy {
            let title = text(&self.win, &s.title, 16., 0.96, true, width - 52. - 60.);
            title.set_ellipsize(pango::EllipsizeMode::End);
            v.heading = Some(title);
            top = 44.;
        } else if mode != Mode::Entry {
            let title = text(&self.win, &s.title, 16., 0.96, true, inner);
            top = 20. + height(&title);
            v.heading = Some(title);
        }
        if v.menu {
            top += if top == 0. { 50. } else { 48. };
        }
        if let Some(im) = &v.preview {
            top += gap(top) + im.height() as f64;
        }
        v.steps_label = None;
        if mode == Mode::Entry && !s.steps.is_empty() {
            let n = s.steps.len();
            let label = if s.ru {
                format!("Шаги · {n}")
            } else {
                format!("Steps · {n}")
            };
            let l = text(&self.win, &label, 13., 0.66, true, 0.);
            top += gap(top) + height(&l);
            v.steps_label = Some(l);
        }
        if !s.thought.is_empty() {
            v.thought_at = s.steps.len();
        }
        v.steps.clear();
        if mode == Mode::Busy || v.expanded {
            for (kind, label) in &s.steps {
                let mark = match kind.as_str() {
                    "done" => "✓",
                    "failed" => "×",
                    _ => "·",
                };
                let label = label.split_whitespace().collect::<Vec<_>>().join(" ");
                v.steps.push((
                    text(&self.win, mark, 13., 0.66, false, 0.),
                    text(&self.win, &label, 13., 0.66, false, inner - 28.),
                ));
            }
        }
        let description = if mode == Mode::Entry {
            s.description.trim()
        } else {
            ""
        };
        let body = [description, s.body.trim()]
            .into_iter()
            .filter(|t| !t.is_empty())
            .collect::<Vec<_>>()
            .join("\n");
        v.body = (!body.is_empty()).then(|| text(&self.win, &body, 15., 0.96, false, inner));
        let content = stack(v, v.thought.extent.goal(), |_, _| {});
        top += lead(v, top, content) + content;
        if top > 0. {
            top += trail(mode);
        }
        let bottom = foot(v);
        let title = v.state.title.clone();
        Self::fade(v, now, Source::Status, title);
        (width, top + bottom)
    }

    fn frame(v: &View) -> (Rect, f64) {
        Self::frame_of(v, v.w.value(v.at), v.h.value(v.at))
    }

    fn frame_of(v: &View, w: f64, h: f64) -> (Rect, f64) {
        let (w, h) = (w.round(), h.round());
        let b = Rect::new(((v.width as f64 - w) / 2.).round(), 26., w, h);
        (b, (h / 2.).min(RADIUS))
    }

    fn shape(&self, v: &mut View, b: Rect, r: f64) {
        let shape = (b.w as i32, b.h as i32, r.round() as i32);
        if v.shape == shape {
            return;
        }
        // Always clip the X11 bounding shape to the painted glass so compositors
        // like picom do not blur or shadow the transparent window padding.
        let area = b.region(r);
        self.win.input_shape_combine_region(Some(&area));
        self.win.shape_combine_region(Some(&area));
        v.shape = shape;
    }

    fn draw(&self, c: &Context) {
        let now = self.now();
        let mut v = self.view.borrow_mut();
        let mode = v.state.mode;
        if mode == Mode::Hidden {
            return;
        }
        let (b, r) = Self::frame(&v);
        c.save().unwrap();
        glass::paint(c, b, r, v.glass.as_ref());
        b.rounded(c, r);
        c.clip();
        let mut scene = Scene {
            win: &self.win,
            c,
            now,
            hits: Vec::new(),
            hover: v.hover,
            pressed: v.pressed,
            thinking_since: v.thinking_since,
        };
        if mode == Mode::Pill {
            self.pill(&mut scene, &mut v, b);
        } else {
            self.panel(&mut scene, &mut v, b);
        }
        c.restore().unwrap();
        v.hits = scene.hits;
    }

    fn pill(&self, scene: &mut Scene, v: &mut View, b: Rect) {
        let c = scene.c;
        // The head row moves from the pill's insets to the card's as it opens.
        let open = ((b.h - 40.) / 40.).clamp(0., 1.);
        let cy = b.y + 20. + 12. * open;
        let x = b.x + 14. + 10. * open;
        scene.sign(x, cy, v.state.sign());
        let stop = b.x + b.w - 20. - 16. * open;
        if !v.state.session {
            scene
                .hits
                .push(("open", Rect::new(b.x, b.y, stop - b.x - 20., 40.)));
        }
        if let Some(line) = &v.heading {
            // The line is laid out for the width the pill is growing to: the
            // words open with it instead of running under the button.
            c.save().unwrap();
            c.rectangle(b.x, b.y, (stop - 20. - b.x).max(0.), b.h);
            c.clip();
            faded(c, v.head_fade.value(scene.now), || {
                scene.label(line, x + 26. + 2. * open, cy - first_line(line) / 2.);
            });
            c.restore().unwrap();
        }
        scene.icon("stop", stop, cy, false);
        let ask = v.state.ask.as_ref().filter(|_| v.state.session);
        if v.card.is_empty() && ask.is_none() {
            v.overflow = 0.;
            return;
        }
        // The buttons stand where the finished card will have them, and the
        // card uncovers them as it grows.
        let buttons = ask.map(|ask| self.buttons(&ask.yes, &ask.no, v.w.goal().round()));
        let foot = buttons
            .as_ref()
            .map_or(FOOT_NOTE, |buttons| 12. + buttons.height);
        let top = b.y
            + match (ask, &v.heading) {
                (Some(_), Some(title)) => HEAD_ASK + height(title) + 8.,
                _ => HEAD_NOTE,
            };
        let end = b.y + b.h - foot;
        let actual = card_height(v);
        let limit = (v.height - 52) as f64 - (top - b.y) - foot;
        v.overflow = (actual - limit).max(0.);
        v.scroll = v.scroll.min(v.overflow);
        let alpha = v.body_fade.value(scene.now);
        let room = end - top;
        if room >= 1. && !v.card.is_empty() {
            c.save().unwrap();
            c.rectangle(b.x, top, b.w, room);
            c.clip();
            faded(c, alpha, || {
                let mut y = top - v.scroll;
                for (gap, l) in &v.card {
                    y += gap;
                    scene.label(l, b.x + 24., y);
                    y += height(l);
                }
            });
            c.restore().unwrap();
            if v.overflow > 1. && !v.h.running(scene.now) {
                scrollbar(c, b, top, room, v.scroll / v.overflow, room / actual);
            }
        }
        if let Some((ask, buttons)) = ask.zip(buttons) {
            let (full, _) = Self::frame_of(v, v.w.goal(), v.h.goal());
            let y = full.y + full.h - buttons.height;
            let place = |r: Rect| Rect::new(full.x + r.x, y + r.y, r.w, r.h);
            scene.button("deny", &ask.no, place(buttons.no), false);
            scene.button("allow", &ask.yes, place(buttons.yes), true);
        }
    }

    fn panel(&self, scene: &mut Scene, v: &mut View, b: Rect) {
        let c = scene.c;
        let mut y = self.heading(scene, v, b);
        if v.menu {
            y += if y == b.y { 14. } else { 12. };
            self.menu_row(scene, v, b, y);
            y += 36.;
        }
        if let Some(im) = &v.preview {
            y += gap(y - b.y);
            let width = im.width() as f64;
            let height = im.height() as f64;
            scene.grid(
                im,
                Rect::new(b.x + (b.w - width) / 2., y, width, height),
                v.state.mark,
            );
            y += height;
        }
        if let Some(l) = &v.steps_label {
            y += gap(y - b.y);
            scene.label(l, b.x + 24., y);
            let cx = b.x + 35. + l.pixel_size().0 as f64;
            let cy = y + height(l) / 2.;
            let d = if v.expanded { -2. } else { 2. };
            c.move_to(cx - 4., cy - d);
            c.line_to(cx, cy + d);
            c.line_to(cx + 4., cy - d);
            c.set_source_rgba(1., 1., 1., 0.66);
            c.set_line_width(1.45);
            c.stroke().unwrap();
            scene.hits.push((
                "steps",
                Rect::new(b.x + 12., y - 10., cx - b.x + 4., height(l) + 20.),
            ));
            y += height(l);
        }
        let end = (b.y + b.h - foot(v)).max(b.y);
        let content = stack(v, v.thought.extent.goal(), |_, _| {});
        y += lead(v, y - b.y, content);
        self.contents(scene, v, b, y, end);
        if v.state.deciding() {
            self.decisions(scene, v, b, end);
        }
        if v.state.editing() {
            self.composer(scene, v, b, end);
            // The text view acquires its final allocation before the animated
            // background has grown. Clip native drawing to the current frame.
            c.save().unwrap();
            c.rectangle(
                b.x,
                end.max(b.y) + 5.,
                b.w,
                (b.y + b.h - end.max(b.y) - 12.).max(0.),
            );
            c.clip();
            // GTK 3 draws the typed text with the alpha of the last Pango run,
            // the faint hint otherwise. This dot is outside the clip.
            scene.label(&text(&self.win, ".", 1., 0.96, false, 0.), b.x, b.y - 40.);
            self.win.propagate_draw(&self.fixed, c);
            c.restore().unwrap();
        }
    }

    fn heading(&self, scene: &mut Scene, v: &View, b: Rect) -> f64 {
        let Some(title) = &v.heading else { return b.y };
        let busy = v.state.mode == Mode::Busy;
        let (x, y) = if busy {
            let cy = b.y + 32.;
            scene.sign(b.x + 24., cy, v.state.sign());
            (52., cy - height(title) / 2.)
        } else {
            (24., b.y + 20.)
        };
        faded(scene.c, v.head_fade.value(scene.now), || {
            scene.label(title, b.x + x, y);
        });
        if v.state.busy {
            scene.icon("stop", b.x + b.w - 36., b.y + 32., false);
        }
        if busy { b.y + 44. } else { y + height(title) }
    }

    fn contents(&self, scene: &Scene, v: &mut View, b: Rect, top: f64, end: f64) {
        let c = scene.c;
        let tail = v.thought.extent.value(scene.now);
        let actual = stack(v, tail, |_, _| {});
        let pad = trail(v.state.mode);
        let room = (end - top - pad).max(0.);
        let limit = (v.height - 52) as f64 - (top - b.y) - (b.y + b.h - end) - pad;
        v.overflow = (actual - limit).max(0.);
        v.scroll = v.scroll.min(v.overflow);
        if room < 1. || actual < 1. {
            return;
        }
        let offset = if v.state.mode == Mode::Busy {
            v.overflow - v.scroll
        } else {
            v.scroll
        };
        let y = top - offset;
        c.save().unwrap();
        c.rectangle(b.x + 11., top, b.w - 22., room);
        c.clip();
        faded(c, v.body_fade.value(scene.now), || {
            stack(v, tail, |item, dy| match item {
                Item::Step(mark, label) => {
                    let inset = (20. - mark.pixel_size().0 as f64) / 2.;
                    scene.label(mark, b.x + 24. + inset, y + dy);
                    scene.label(label, b.x + 52., y + dy);
                }
                Item::Body(l) => scene.label(l, b.x + 24., y + dy),
                Item::Thought => v.thought.paint(
                    &self.win,
                    c,
                    Rect::new(b.x + 24., y + dy, b.w - 48., tail),
                    scene.now,
                ),
            });
        });
        c.restore().unwrap();
        if v.overflow > 1. && !v.h.running(scene.now) {
            scrollbar(c, b, top, room, offset / v.overflow, room / actual);
        }
    }

    fn composer(&self, scene: &mut Scene, v: &View, b: Rect, y: f64) {
        if y > b.y + 1. {
            scene.c.rectangle(b.x + 24., y, b.w - 48., 1.);
            scene.c.set_source_rgba(1., 1., 1., 0.12);
            scene.c.fill().unwrap();
        }
        let bottom = b.y + b.h;
        if !v.has_text && self.input().is_empty() {
            let s = &v.state;
            let prompt = if s.mode == Mode::Question {
                s.tr("Your reply", "Твой ответ")
            } else if !s.mic.is_empty() {
                s.tr("Listening…", "Слушаю…")
            } else if v.body.is_some() {
                s.tr("Ask a follow-up…", "Уточнить…")
            } else {
                s.tr("Ask Kvist…", "Попроси Kvist…")
            };
            let l = text(&self.win, prompt, 19., 0.48, false, 0.);
            // Just past the empty field's caret, not across it.
            scene.label(&l, b.x + 26., y + 30. - height(&l) / 2.);
        }
        let (op, recording) = if v.has_text || v.state.mode == Mode::Question {
            ("submit", false)
        } else {
            ("mic", !v.state.mic.is_empty())
        };
        // The glyph, not its hover circle, ends on the right edge of the card.
        let inset = if op == "mic" { 32. } else { 40. };
        scene.icon(op, b.x + b.w - inset, bottom - 30., recording);
        let adj = self.field.vadjustment();
        if v.input_h == v.line * 6 && adj.upper() > adj.page_size() + 1. {
            let scale = (v.input_h as f64) / adj.upper();
            scene.c.rectangle(
                b.x + b.w - 64.,
                y + 16. + adj.value() * scale,
                2.,
                adj.page_size() * scale,
            );
            scene.c.set_source_rgba(1., 1., 1., 0.43);
            scene.c.fill().unwrap();
        }
    }

    fn decisions(&self, scene: &mut Scene, v: &View, b: Rect, y: f64) {
        let s = &v.state;
        let (op, caption) = match s.mode {
            Mode::Review => ("execute", s.tr("Confirm", "Подтвердить")),
            Mode::Vision => ("yes", s.tr("Enable Vision", "Включить Vision")),
            _ => ("yes", s.tr("Allow", "Разрешить")),
        };
        let refuse = s.tr("No, don't", "Не надо");
        let buttons = self.buttons(caption, refuse, b.w);
        let place = |r: Rect| Rect::new(b.x + r.x, y + r.y, r.w, r.h);
        scene.button("no", refuse, place(buttons.no), false);
        scene.button(op, caption, place(buttons.yes), true);
    }

    fn menu_row(&self, scene: &mut Scene, v: &View, b: Rect, y: f64) {
        let s = &v.state;
        let list = [
            ("arm", s.tr("Pick window", "Выбрать окно"), 1.45),
            ("grid", s.tr("Grid", "Сетка"), 0.95),
            ("vision", if s.live { "✓ Vision" } else { "Vision" }, 0.97),
            ("help", s.tr("Help", "Справка"), 1.),
            ("quit", s.tr("Quit", "Выйти"), 0.93),
        ];
        let mut x = b.x + 14.;
        let scale = (b.w - 28. - 4. * 8.) / 5.3;
        for (op, title, n) in list {
            let w = n * scale;
            scene.button(op, title, Rect::new(x, y, w, 36.), false);
            x += w + 8.;
        }
    }
}

/// An answer is open until its reading time runs out; a question hides it.
fn reading(v: &View) -> bool {
    let s = &v.state;
    s.mode == Mode::Pill
        && s.session
        && s.ask.is_none()
        && !s.note.trim().is_empty()
        && v.note_left > 0.
}

/// What stands under the text rows of a panel: the field or the buttons.
fn foot(v: &View) -> f64 {
    if v.state.editing() {
        composer_height(v)
    } else if v.state.deciding() {
        50.
    } else {
        0.
    }
}

fn composer_height(v: &View) -> f64 {
    60. + (v.input_h - v.line) as f64
}

/// The space above a block: the card's own inset, or the step between blocks.
fn gap(above: f64) -> f64 {
    if above == 0. { 20. } else { 12. }
}

/// The space above the text rows: 8 under a title, a block's gap otherwise.
fn lead(v: &View, above: f64, content: f64) -> f64 {
    if content <= 0. {
        0.
    } else if v.state.mode != Mode::Entry || (v.steps_label.is_some() && !v.steps.is_empty()) {
        8.
    } else {
        gap(above)
    }
}

/// The space under the text rows: the card's edge, the buttons or the field.
fn trail(mode: Mode) -> f64 {
    match mode {
        Mode::Busy => 20.,
        Mode::Entry | Mode::Question => 16.,
        _ => 12.,
    }
}

/// The height of a heading's first row: what sits level with the sign.
fn first_line(l: &Layout) -> f64 {
    let mut iter = l.iter();
    let (_, row) = iter.line_extents();
    (row.height() as f64 / pango::SCALE as f64).round()
}

fn card_height(v: &View) -> f64 {
    v.card.iter().map(|(gap, l)| gap + height(l)).sum()
}

fn faded(c: &Context, alpha: f64, draw: impl FnOnce()) {
    if alpha >= 1. {
        return draw();
    }
    c.push_group();
    draw();
    c.pop_group_to_source().unwrap();
    c.paint_with_alpha(alpha).unwrap();
}

fn scrollbar(c: &Context, b: Rect, top: f64, room: f64, at: f64, share: f64) {
    let len = room * share;
    c.rectangle(b.x + b.w - 9., top + (room - len) * at, 2., len);
    c.set_source_rgba(1., 1., 1., 0.48);
    c.fill().unwrap();
}

enum Item<'a> {
    Step(&'a Layout, &'a Layout),
    Thought,
    Body(&'a Layout),
}

// Measure and place exactly the same rows. Keep the fading thought above
// any calls arriving during the fold, without reserving an empty row.
fn stack(v: &View, tail: f64, mut put: impl FnMut(Item, f64)) -> f64 {
    let mut y = 0.;
    let thinking = tail > 0.01;
    let at = v.thought_at.min(v.steps.len());
    let block = tail.min(12.);
    for i in 0..=v.steps.len() {
        if i == at && thinking {
            if i > 0 {
                y += block;
            }
            put(Item::Thought, y);
            y += tail;
        }
        if let Some((mark, label)) = v.steps.get(i) {
            if i == at && thinking {
                y += block;
            } else if i > 0 {
                y += 4.;
            }
            put(Item::Step(mark, label), y);
            y += height(label);
        }
    }
    if let Some(row) = &v.body {
        if !v.steps.is_empty() {
            y += 12.;
        } else if thinking {
            y += block;
        }
        put(Item::Body(row), y);
        y += height(row);
    }
    y
}

fn hit(v: &View, x: f64, y: f64) -> (&'static str, Rect) {
    v.hits
        .iter()
        .rev()
        .find(|(_, b)| b.contains(x, y))
        .copied()
        .unwrap_or_default()
}
