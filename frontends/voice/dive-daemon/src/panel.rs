use crate::{
    editor::History,
    glass::{self, Rect},
    scene::{Mode, Scene, State, Thought, Tween, height, text},
};
use gtk::{
    cairo::Context,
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

#[derive(Default)]
struct View {
    state: State,
    glass: Option<Pixbuf>,
    preview: Option<Pixbuf>,
    width: i32,
    height: i32,
    w: Tween,
    h: Tween,
    wave_at: f64,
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
    steps: Vec<Layout>,
    thought_at: usize,
    heading: Option<Layout>,
    input_h: i32,
    line: i32,
    has_text: bool,
    shape: (i32, i32, i32),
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
                font: 21px "Inter", "Noto Sans", sans-serif;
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
        let field = gtk::ScrolledWindow::new(gtk::Adjustment::NONE, gtk::Adjustment::NONE);
        field.set_policy(gtk::PolicyType::Never, gtk::PolicyType::External);
        field.add(&editor);
        fixed.put(&field, 0, 0);
        fixed.show();
        editor.show();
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
            if event.button() == 1 {
                let mut v = ui.view.borrow_mut();
                v.pressed = hit(&v, x, y).0;
                ui.win.queue_draw();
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
        } else if v.state.pinned && !v.state.deciding() {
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

    fn click(&self, x: f64, y: f64) {
        let mut v = self.view.borrow_mut();
        let (op, b) = hit(&v, x, y);
        let pressed = std::mem::take(&mut v.pressed);
        self.win.queue_draw();
        if op != pressed || op.is_empty() {
            return;
        }
        v.menu = false;
        if op == "steps" {
            v.expanded = !v.expanded;
            self.dirty.set(true);
            return;
        }
        drop(v);
        match op {
            "submit" => self.submit(),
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
            let bottom = 64. + (v.input_h - v.line) as f64;
            let top = (v.h.goal() - bottom).max(0.) + 26.;
            x >= 44. && x <= (v.width - 80) as f64 && y >= top && y <= top + bottom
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
        v.height = if v.state.mode == Mode::Pill {
            100
        } else {
            monitor.height().min(526).min(monitor.height() / 2 + 58)
        };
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
        if old != mode || state.request != v.state.request {
            v.hover = "";
            v.cursor = "default";
            v.pressed = "";
            v.hits.clear();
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
                if moved {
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
                let (b, r) = Self::frame(&v, now);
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
        if self.dirty.replace(false) {
            self.layout(&mut v, now, false);
            self.win.queue_draw();
        }
        if v.state.editing() && (v.h.running(now) || v.shape.1 != v.h.value(now).round() as i32) {
            self.place_editor(&v, now);
        }
        let animating = v.w.running(now)
            || v.h.running(now)
            || v.thought.extent.running(now)
            || v.shape.0 != v.w.value(now).round() as i32
            || v.shape.1 != v.h.value(now).round() as i32;
        let waving = (v.state.busy || v.state.mode == Mode::Pill) && now - v.wave_at >= 1. / 24.;
        if animating || waving {
            if waving {
                v.wave_at = now;
            }
            self.win.queue_draw();
        }
    }

    fn place_editor(&self, v: &View, now: f64) {
        let bottom = 64. + (v.input_h - v.line) as f64;
        let pos = (v.h.value(now) - bottom).max(0.) + 26. + (64. - v.line as f64) / 2.;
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
        let width = v.width - 48 - 84;
        let l = self.editor.create_pango_layout(Some(&input));
        l.set_width((width - 2) * pango::SCALE);
        l.set_wrap(pango::WrapMode::WordChar);
        let line = self.editor.create_pango_layout(Some("Aя")).pixel_size().1;
        v.line = line;
        v.input_h = l.pixel_size().1.clamp(line, line * 6);
        self.field.set_size_request(width, v.input_h);
        self.field.show();
        self.editor.grab_focus();
    }

    fn layout(&self, v: &mut View, now: f64, opening: bool) {
        self.measure_input(v);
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
            Mode::Pill => 226_f64.min(max_w),
            Mode::Busy if !v.roomy => 288_f64.min(max_w),
            _ => max_w,
        };
        let mut top = 0.;
        if mode != Mode::Entry {
            let headed = matches!(mode, Mode::Busy | Mode::Pill);
            let title = text(
                &self.win,
                &s.title,
                if headed { 16. } else { 18. },
                1.,
                true,
                width - 115.,
            );
            if headed {
                title.set_ellipsize(pango::EllipsizeMode::End);
            }
            top = if mode == Mode::Pill {
                46.
            } else if headed {
                56.
            } else {
                height(&title) + 33.
            };
            v.heading = Some(title);
        } else {
            v.heading = None;
        }
        if v.menu {
            top += 48.;
        }
        if let Some(im) = &v.preview {
            top += im.height() as f64 + if mode == Mode::Entry { 20. } else { 10. };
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
                let caption = format!(
                    "{mark}   {}",
                    label.split_whitespace().collect::<Vec<_>>().join(" ")
                );
                v.steps
                    .push(text(&self.win, &caption, 14., 0.82, false, inner));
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
        v.body = (!body.is_empty()).then(|| text(&self.win, &body, 16., 0.98, false, inner));
        if mode == Mode::Entry && !s.steps.is_empty() {
            top += 42.;
        } else if mode == Mode::Entry && v.body.is_some() && v.preview.is_none() {
            top += 19.;
        }
        let tail = v.thought.extent.goal();
        let mut content = stack(v, tail, |_, _| {});
        if content > 0. {
            content += if s.deciding() { 16. } else { 18. };
        }
        let bottom = if s.editing() {
            64. + (v.input_h - v.line) as f64
        } else if s.deciding() {
            56.
        } else {
            0.
        };
        let goal = (top + content + bottom).min((v.height - 52) as f64);
        if opening {
            v.w.snap(width - 8.);
            v.h.snap(goal);
        }
        v.w.set(width, now, 0.22);
        v.h.set(
            goal,
            now,
            if v.thought.extent.running(now) && tail == 0. {
                0.29
            } else {
                0.18
            },
        );
        if s.editing() {
            self.place_editor(v, now);
        }
    }

    fn frame(v: &View, now: f64) -> (Rect, f64) {
        let w = v.w.value(now).round();
        let h = v.h.value(now).round();
        let r = (h / 2.).min(32. - ((h - 64.) * 0.24).clamp(0., 8.));
        let b = Rect::new(((v.width as f64 - w) / 2.).round(), 26., w, h);
        (b, r)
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
        let (b, r) = Self::frame(&v, now);
        self.shape(&mut v, b, r);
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
        };
        let mut y = self.heading(&mut scene, &v, b);
        if v.menu {
            self.menu_row(&mut scene, &v, b, y);
            y += 48.;
        }
        if let Some(im) = &v.preview {
            if mode == Mode::Entry {
                y += 10.;
            }
            let width = im.width() as f64;
            let height = im.height() as f64;
            scene.grid(
                im,
                Rect::new(b.x + (b.w - width) / 2., y, width, height),
                v.state.mark,
            );
            y += height + 10.;
        }
        if mode == Mode::Entry && !v.state.steps.is_empty() {
            let n = v.state.steps.len();
            let label = if v.state.ru {
                format!("Шаги · {n}")
            } else {
                format!("Steps · {n}")
            };
            let l = text(&self.win, &label, 14., 0.81, true, 0.);
            scene.label(&l, b.x + 24., y + 15.);
            let cx = b.x + 35. + l.pixel_size().0 as f64;
            let cy = y + 24.;
            let d = if v.expanded { -2. } else { 2. };
            c.move_to(cx - 4., cy - d);
            c.line_to(cx, cy + d);
            c.line_to(cx + 4., cy - d);
            c.set_source_rgba(1., 1., 1., 0.74);
            c.set_line_width(1.45);
            c.stroke().unwrap();
            scene
                .hits
                .push(("steps", Rect::new(b.x + 12., y, cx - b.x + 16., 42.)));
            y += 42.;
        } else if mode == Mode::Entry && v.body.is_some() && v.preview.is_none() {
            y += 19.;
        }
        let bottom = if v.state.editing() {
            64. + (v.input_h - v.line) as f64
        } else if v.state.deciding() {
            56.
        } else {
            0.
        };
        let end = (b.y + b.h - bottom).max(b.y);
        self.contents(&scene, &mut v, b, y, end);
        if v.state.deciding() {
            self.decisions(&mut scene, &v, b, end);
        }
        if v.state.editing() {
            self.composer(&mut scene, &v, b, end);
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
            self.win.propagate_draw(&self.fixed, c);
            c.restore().unwrap();
        }
        c.restore().unwrap();
        v.hits = scene.hits;
    }

    fn heading(&self, scene: &mut Scene, v: &View, b: Rect) -> f64 {
        let Some(title) = &v.heading else { return b.y };
        let pill = v.state.mode == Mode::Pill;
        let active = pill || v.state.mode == Mode::Busy;
        let h = if pill {
            46.
        } else if active {
            56.
        } else {
            height(title) + 33.
        };
        let cy = b.y + h / 2.;
        if active {
            scene.wave(b.x + if pill { 18. } else { 25. }, cy);
            if pill {
                scene.hits.push(("open", Rect::new(b.x, b.y, b.w - 44., h)));
            }
        }
        let x = if pill {
            49.
        } else if active {
            58.
        } else {
            24.
        };
        scene.label(title, b.x + x, cy - height(title) / 2.);
        if v.state.busy || pill {
            scene.icon("stop", b.x + b.w - if pill { 24. } else { 30. }, cy, false);
        }
        b.y + h
    }

    fn contents(&self, scene: &Scene, v: &mut View, b: Rect, top: f64, end: f64) {
        let c = scene.c;
        let tail = v.thought.extent.value(scene.now);
        let actual = stack(v, tail, |_, _| {});
        let pad = if v.state.deciding() { 16. } else { 18. };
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
        stack(v, tail, |item, dy| match item {
            Some(l) => scene.label(l, b.x + 24., y + dy),
            None => v.thought.paint(
                &self.win,
                c,
                Rect::new(b.x + 24., y + dy, b.w - 48., tail),
                scene.now,
            ),
        });
        c.restore().unwrap();
        if v.overflow > 1. && !v.h.running(scene.now) {
            let len = room * room / actual;
            let y = top + (room - len) * offset / v.overflow;
            c.rectangle(b.x + b.w - 9., y, 2., len);
            c.set_source_rgba(1., 1., 1., 0.48);
            c.fill().unwrap();
        }
    }

    fn composer(&self, scene: &mut Scene, v: &View, b: Rect, y: f64) {
        if y > b.y + 1. {
            scene.c.rectangle(b.x + 22., y, b.w - 44., 1.);
            scene.c.set_source_rgba(1., 1., 1., 0.17);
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
                s.tr("Ask Kvist…", "Попросите Квист…")
            };
            let l = text(&self.win, prompt, 21., 0.71, false, 0.);
            scene.label(&l, b.x + 28., y + 32. - height(&l) / 2.);
        }
        if v.has_text || v.state.mode == Mode::Question {
            scene.icon("submit", b.x + b.w - 33., bottom - 32., false);
        } else {
            scene.icon(
                "mic",
                b.x + b.w - 33.,
                bottom - 32.,
                !v.state.mic.is_empty(),
            );
        }
        let adj = self.field.vadjustment();
        if v.input_h == v.line * 6 && adj.upper() > adj.page_size() + 1. {
            let scale = (v.input_h as f64) / adj.upper();
            scene.c.rectangle(
                b.x + b.w - 55.,
                y + 18. + adj.value() * scale,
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
        let no = s.tr("Decline", "Отказать");
        let width = if s.mode == Mode::Vision { 166. } else { 144. };
        let x = b.x + b.w - 20. - width;
        scene.button("no", no, Rect::new(x - 125., y, 116., 36.), false);
        scene.button(op, caption, Rect::new(x, y, width, 36.), true);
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
        let mut x = b.x + 18.;
        let scale = (b.w - 68.) / 5.3;
        for (op, title, n) in list {
            let w = n * scale;
            scene.button(op, title, Rect::new(x, y + 12., w, 32.), false);
            x += w + 8.;
        }
    }
}

// Measure and place exactly the same rows. Keep the fading thought above
// any calls arriving during the fold, without reserving an empty row.
fn stack(v: &View, tail: f64, mut put: impl FnMut(Option<&Layout>, f64)) -> f64 {
    let mut y = 0.;
    let at = v.thought_at.min(v.steps.len());
    let gap = (tail / 3.).min(8.);
    for i in 0..=v.steps.len() {
        if i == at && tail > 0.01 {
            if i > 0 {
                y += gap;
            }
            put(None, y);
            y += tail;
        }
        if let Some(row) = v.steps.get(i) {
            if i > 0 {
                y += 4.;
            }
            if i == at {
                y += gap;
            }
            put(Some(row), y);
            y += height(row);
        }
    }
    if let Some(row) = &v.body {
        if !v.steps.is_empty() {
            y += 8.;
        } else if tail > 0. {
            y += gap;
        }
        put(Some(row), y);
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
