//! `/btw <question>`: the person asks how the work goes, and the agent answers beside it.
//!
//! The answer is one request of its own, made here and not in the Python core: the core may be busy with a command
//! or a model's answer, and neither waits for the other. The conversation is read from the session's files, where
//! the core puts every message before it sends it, together with the card of the request (`kernel/agent/btw_card.py`);
//! what no file holds yet (the thought being written now) comes from the events that pass through the gateway.
//! Nothing of the question or the answer enters the conversation or the journal.
//!
//! Two programs use it: the gateway, and `kvist-session --btw` for a core that has no gateway in front of it.

pub mod context;
pub mod endpoint;
pub mod wire;

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use context::{Exchange, Moment, object, text_of};
use endpoint::{Refusal, Target};
use wire::{Answer, Protocol, Shape};

use crate::durable;
use crate::json::{self, Object, Value};
use crate::owner;
use crate::redaction::{redact_text, sanitize_display_text};
use crate::sessions;
use crate::user_config;

const CARD_SUFFIX: &str = ".btw.json";
const CARD_VERSION: i64 = 1;
/// How often a growing answer is sent on, and how often a stop is looked for.
const PACE: Duration = Duration::from_millis(40);
/// A provider this silent has lost the request; a thinking model streams its thought meanwhile.
const LEAST_PATIENCE: f64 = 120.0;
const OPENING_PATIENCE: Duration = Duration::from_secs(20);
const TOKEN_PATIENCE: Duration = Duration::from_secs(20);
const RETRY_DELAY: Duration = Duration::from_secs(2);

/// Where the events for the person go, and where the lines for the core go.
pub trait Outlet: Send + Sync {
    fn show(&self, event: &Object);
    fn tell_core(&self, message: &Object);
}

struct Running {
    session: String,
    moment: Moment,
}

pub struct Btw {
    workspace: PathBuf,
    outlet: Box<dyn Outlet>,
    now: Mutex<Running>,
    earlier: Mutex<HashMap<String, Vec<Exchange>>>,
    stops: Mutex<HashMap<String, Arc<AtomicBool>>>,
    count: AtomicU64,
}

fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

enum Failure {
    Stopped,
    /// The provider refused the request's shape; another shape may pass.
    Shape(String),
    /// Nothing wrong with the request: a limit, an outage, a lost connection.
    Passing(String),
    Told(String),
}

impl Btw {
    pub fn new(workspace: PathBuf, outlet: Box<dyn Outlet>) -> Arc<Btw> {
        Arc::new(Btw {
            workspace,
            outlet,
            now: Mutex::new(Running { session: String::new(), moment: Moment::default() }),
            earlier: Mutex::default(),
            stops: Mutex::default(),
            count: AtomicU64::new(0),
        })
    }

    pub fn set_now(&self, session: &str, moment: Moment) {
        *held(&self.now) = Running { session: session.to_string(), moment };
    }

    pub fn remember(&self, session: &str, exchange: Exchange) {
        held(&self.earlier).entry(session.to_string()).or_default().push(exchange);
    }

    /// Follows the core's events: the session, whether a turn runs, and the thought being written.
    pub fn watch(&self, line: &str) {
        const MARKS: [&str; 5] = ["\"hello\"", "\"session\"", "\"task_state\"", "\"turn_end\"", "\"reasoning_"];
        if !MARKS.iter().any(|mark| line.contains(mark)) {
            return;
        }
        let Some(Value::Object(event)) = json::parse(line) else { return };
        let mut now = held(&self.now);
        match text_of(&event, "type") {
            "hello" | "session" => {
                let session = text_of(&event, "session");
                if !session.is_empty() {
                    now.session = session.to_string();
                }
            }
            "task_state" => {
                now.moment.running = matches!(text_of(&event, "state"), "running" | "resuming" | "awaiting_input" | "pause_requested");
            }
            "turn_end" => now.moment = Moment::default(),
            "reasoning_start" => now.moment.thinking.clear(),
            "reasoning_chunk" => {
                if event.get("append") != Some(&Value::Bool(true)) {
                    now.moment.thinking.clear();
                }
                now.moment.thinking.push_str(text_of(&event, "text"));
            }
            _ => {}
        }
    }

    /// Serves a line of the frontend that is about a side question; false: it is the core's.
    pub fn take(self: &Arc<Self>, line: &str) -> bool {
        if !line.contains("btw") {
            return false;
        }
        let Some(Value::Object(message)) = json::parse(line) else { return false };
        match text_of(&message, "type") {
            "btw_stop" => {
                if let Some(stop) = held(&self.stops).get(text_of(&message, "btw_id")) {
                    stop.store(true, Ordering::Relaxed);
                }
                true
            }
            "command" if text_of(&message, "name").trim().trim_start_matches('/').eq_ignore_ascii_case("btw") => {
                let words = message.get("args").and_then(Value::as_array).unwrap_or_default();
                let words: Vec<&str> = words.iter().filter_map(Value::as_str).collect();
                self.ask(&words.join(" "));
                true
            }
            _ => false,
        }
    }

    /// Answers on a thread of its own; every question ends in one `command_result`.
    pub fn ask(self: &Arc<Self>, question: &str) -> thread::JoinHandle<()> {
        let btw = Arc::clone(self);
        let question = question.trim().to_string();
        let id = format!("btw_{}_{}", std::process::id(), self.count.fetch_add(1, Ordering::Relaxed) + 1);
        let stop = Arc::new(AtomicBool::new(false));
        held(&self.stops).insert(id.clone(), Arc::clone(&stop));
        thread::spawn(move || {
            btw.serve(&id, &question, &stop);
            held(&btw.stops).remove(&id);
        })
    }

    fn serve(&self, id: &str, question: &str, stop: &AtomicBool) {
        if question.is_empty() {
            return self.result(id, false, "Usage: /btw <question> / Использование: /btw <вопрос>");
        }
        self.event(id, question, "started", "");
        let (session, moment) = {
            let now = held(&self.now);
            (now.session.clone(), now.moment.clone())
        };
        match self.answer(id, question, &session, &moment, stop) {
            Ok(answer) => {
                self.remember(&session, Exchange { question: question.to_string(), answer: answer.clone() });
                self.event(id, question, "done", &answer);
                self.result(id, true, &answer);
            }
            Err(Failure::Stopped) => {
                self.event(id, question, "stopped", "");
                self.result(id, false, "");
            }
            Err(Failure::Shape(reason) | Failure::Passing(reason) | Failure::Told(reason)) => {
                let reason = sanitize_display_text(&redact_text(&reason));
                self.event(id, question, "failed", &reason);
                self.result(id, false, &reason);
            }
        }
    }

    fn event(&self, id: &str, question: &str, state: &str, text: &str) {
        self.outlet.show(&object([
            ("type", "btw".into()),
            ("btw_id", id.into()),
            ("question", redact_text(question).into()),
            ("state", state.into()),
            ("text", text.into()),
        ]));
    }

    fn result(&self, id: &str, ok: bool, message: &str) {
        self.outlet.show(&object([
            ("type", "command_result".into()),
            ("name", "btw".into()),
            ("ok", ok.into()),
            ("message", message.into()),
            ("effects", object([("btw_id", id.into())]).into()),
        ]));
    }

    fn answer(&self, id: &str, question: &str, session: &str, moment: &Moment, stop: &AtomicBool) -> Result<String, Failure> {
        if !owner::is_owned(&self.workspace) {
            return Err(nothing_yet());
        }
        let (card, mut messages) = self.conversation(session, moment.running, stop)?;
        let protocol = Protocol::named(text_of(&card, "protocol")).ok_or_else(nothing_yet)?;
        let native = card.get("native").is_some_and(Value::is_true);
        if native {
            context::close_open_calls(&mut messages, moment.running);
        } else {
            messages = context::as_text_protocol(&messages);
        }
        let earlier = held(&self.earlier).get(session).cloned().unwrap_or_default();
        let asked = context::question_message(question, moment, &earlier);
        let target = self.target(&card, protocol, stop)?;
        let own_shape = {
            let mut messages = messages.clone();
            messages.push(context::said("user", &asked));
            self.request(&card, protocol, &target, &messages, true)
        };
        // A model that answers with a call instead of words, or a provider that refuses this history, is asked once
        // more with the conversation as plain text and no tools at all.
        match self.send(id, question, &card, &target, protocol, &own_shape, stop) {
            Ok(answer) if !answer.is_empty() => Ok(answer),
            Ok(_) | Err(Failure::Shape(_)) => {
                let plain = self.request(&card, protocol, &target, &context::as_transcript(&messages, &asked), false);
                match self.send(id, question, &card, &target, protocol, &plain, stop)? {
                    answer if answer.is_empty() => Err(Failure::Told("The model gave no answer. / Модель не ответила.".to_string())),
                    answer => Ok(answer),
                }
            }
            Err(failure) => Err(failure),
        }
    }

    /// A session's first turn takes seconds before its first request is on disk: a question asked then waits for it.
    fn conversation(&self, session: &str, running: bool, stop: &AtomicBool) -> Result<(Object, Vec<Object>), Failure> {
        let started = Instant::now();
        loop {
            if let Some(found) = conversation(&self.workspace, session) {
                return Ok(found);
            }
            if stop.load(Ordering::Relaxed) {
                return Err(Failure::Stopped);
            }
            if !running || started.elapsed() > OPENING_PATIENCE {
                return Err(nothing_yet());
            }
            thread::sleep(Duration::from_millis(100));
        }
    }

    fn target(&self, card: &Object, protocol: Protocol, stop: &AtomicBool) -> Result<Target, Failure> {
        let started = Instant::now();
        let mut asked = false;
        loop {
            let config = user_config::load().map_err(|error| Failure::Told(error.message().to_string()))?;
            match endpoint::target(&config, card, protocol, epoch()) {
                Ok(target) => return Ok(target),
                Err(Refusal::Told(reason)) => return Err(Failure::Told(reason)),
                Err(Refusal::PlanTokenExpired) if started.elapsed() > TOKEN_PATIENCE => {
                    return Err(Failure::Told("ChatGPT access has run out. Sign in again. / Доступ к ChatGPT истёк. Войди снова.".to_string()));
                }
                Err(Refusal::PlanTokenExpired) => {
                    // Renewing it checks an identity and rewrites the config: the core does that, in one place.
                    if !asked {
                        asked = true;
                        self.outlet.tell_core(&object([("type", "btw_access".into())]));
                    }
                    if stop.load(Ordering::Relaxed) {
                        return Err(Failure::Stopped);
                    }
                    thread::sleep(Duration::from_millis(200));
                }
            }
        }
    }

    fn request(&self, card: &Object, protocol: Protocol, target: &Target, messages: &[Object], whole: bool) -> String {
        let none = Object::new();
        let params = card.get("params").and_then(Value::as_object).unwrap_or(&none);
        // Refused with its settings, the request goes again without them; Anthropic requires its output limit.
        let bare = Object::from_pairs(params.iter().filter(|(key, _)| key == "max_tokens").cloned().collect());
        let shape = Shape {
            protocol,
            model: text_of(card, "model"),
            tools: if whole { card.get("tools").and_then(Value::as_array).unwrap_or_default() } else { &[] },
            params: if whole { params } else { &bare },
            late_tools: if whole { text_of(card, "late_tools") } else { "" },
            cache_key: text_of(card, "cache_key"),
            // The subscription's backend answers in streams only.
            stream: protocol == Protocol::ChatGpt || card.get("stream").is_none_or(Value::is_true),
            cache_marks: whole && target.anthropic_direct,
        };
        Value::Object(wire::body(&shape, messages)).to_compact()
    }

    #[allow(clippy::too_many_arguments)]
    fn send(
        &self, id: &str, question: &str, card: &Object, target: &Target, protocol: Protocol, body: &str, stop: &AtomicBool,
    ) -> Result<String, Failure> {
        let patience = Duration::from_secs_f64(card.get("timeout").and_then(Value::as_float).unwrap_or(0.0).clamp(LEAST_PATIENCE, 3600.0));
        let mut sent = String::new();
        let mut retried = false;
        loop {
            let outcome = self.stream(id, question, target, protocol, body, patience, stop, &mut sent);
            match outcome {
                // Words already on the screen are not started over.
                Err(Failure::Passing(_)) if !retried && sent.is_empty() => {
                    retried = true;
                    let until = Instant::now() + RETRY_DELAY;
                    while Instant::now() < until {
                        if stop.load(Ordering::Relaxed) {
                            return Err(Failure::Stopped);
                        }
                        thread::sleep(PACE);
                    }
                }
                outcome => {
                    let answer = outcome?;
                    self.report(card, &answer);
                    return Ok(redact_text(wire::shown(&answer.text, true)));
                }
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn stream(
        &self, id: &str, question: &str, target: &Target, protocol: Protocol, body: &str, patience: Duration, stop: &AtomicBool, sent: &mut String,
    ) -> Result<Answer, Failure> {
        // The request runs on a thread of its own: a stop must not wait for a provider that is silent.
        let (lines, incoming) = mpsc::channel::<Result<String, Failure>>();
        let (url, headers, body) = (target.url.clone(), target.headers.clone(), body.to_string());
        thread::spawn(move || {
            if let Err(failure) = read_stream(&url, &headers, &body, patience, &lines) {
                let _ = lines.send(Err(failure));
            }
        });
        let mut answer = Answer::default();
        // What came outside the event stream: the whole answer, when the provider does not stream.
        let mut unstreamed = String::new();
        let mut due = Instant::now();
        loop {
            if stop.load(Ordering::Relaxed) {
                return Err(Failure::Stopped);
            }
            let open = match incoming.recv_timeout(PACE) {
                Ok(line) => {
                    let line = line?;
                    match line.starts_with("data:") {
                        true => answer.take_line(protocol, &line),
                        false => unstreamed.push_str(&line),
                    }
                    true
                }
                Err(RecvTimeoutError::Timeout) => true,
                Err(RecvTimeoutError::Disconnected) => {
                    if !answer.ended && answer.text.is_empty() {
                        answer.take_whole(protocol, &unstreamed);
                    }
                    false
                }
            };
            if let Some(reason) = answer.failure.take() {
                return Err(Failure::Told(reason));
            }
            if !open || Instant::now() >= due {
                due = Instant::now() + PACE;
                self.grow(id, question, &answer.text, sent);
            }
            if !open {
                if answer.ended || !answer.text.is_empty() {
                    return Ok(answer);
                }
                return Err(Failure::Passing("The answer was cut off. / Ответ оборвался.".to_string()));
            }
        }
    }

    /// Sends what is new of the answer. Redacted as a whole each time: a secret cut in two pieces would pass.
    fn grow(&self, id: &str, question: &str, text: &str, sent: &mut String) {
        let text = redact_text(wire::shown(text, false));
        if let Some(piece) = text.strip_prefix(sent.as_str())
            && !piece.is_empty()
        {
            self.event(id, question, "delta", piece);
            *sent = text;
        }
    }

    /// The core keeps the session's totals and knows the prices: it is told what the answer took.
    fn report(&self, card: &Object, answer: &Answer) {
        let count = |number: Option<i64>| number.map_or(Value::Null, Value::from);
        self.outlet.tell_core(&object([
            ("type", "btw_spent".into()),
            ("model", text_of(card, "model").into()),
            ("input_tokens", count(answer.usage.input)),
            ("output_tokens", count(answer.usage.output)),
            ("cache_read_tokens", count(answer.usage.cache_read)),
            ("cache_write_tokens", count(answer.usage.cache_write)),
        ]));
    }
}

fn nothing_yet() -> Failure {
    Failure::Told("There is no conversation to ask about yet. / Разговора, о котором можно спросить, пока нет.".to_string())
}

fn epoch() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |time| time.as_secs_f64())
}

/// The session's card and its messages as they are on disk now; `None` before the first request of a session.
fn conversation(workspace: &Path, session: &str) -> Option<(Object, Vec<Object>)> {
    if !sessions::is_valid_name(session) {
        return None;
    }
    let folder = workspace.join(".kvist").join("sessions");
    let read = |suffix: &str| {
        let path = durable::validate_storage_path(&folder.join(format!("{session}{suffix}")), workspace).ok()?;
        String::from_utf8(durable::read_private_bytes(&path, workspace).ok()??).ok()
    };
    let Value::Object(card) = json::parse(&read(CARD_SUFFIX)?)? else { return None };
    if card.get("version").and_then(Value::as_int) != Some(CARD_VERSION) {
        return None;
    }
    let messages: Vec<Object> = if text_of(&card, "kind") == "chat" {
        card.get("messages")?.as_array()?.iter().filter_map(Value::as_object).cloned().collect()
    } else {
        let tools = context::digest_of(card.get("tools")?);
        context::run_messages(&read(crate::journal::NATIVE_SUFFIX)?, &tools)
    };
    (!messages.is_empty()).then_some((card, messages))
}

/// Sends the request and passes on every line of the answer; returns when the stream ends or nobody listens.
fn read_stream(
    url: &str, headers: &[(String, String)], body: &str, patience: Duration, lines: &mpsc::Sender<Result<String, Failure>>,
) -> Result<(), Failure> {
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_connect(Some(Duration::from_secs(10)))
        .timeout_per_read(Some(patience))
        .http_status_as_error(false)
        // Compressed, the words would arrive in blocks.
        .accept_encoding("identity")
        .build()
        .into();
    let mut request = agent.post(url).header("Content-Type", "application/json");
    for (name, value) in headers {
        request = request.header(name.as_str(), value.as_str());
    }
    let mut response = request.send(body).map_err(|error| Failure::Passing(format!("Cannot reach the model: {error} / Нет связи с моделью: {error}")))?;
    let status = response.status().as_u16();
    if status >= 300 {
        let mut told = String::new();
        let _ = response.body_mut().as_reader().take(4096).read_to_string(&mut told);
        let reason = format!("HTTP {status}: {}", told.trim());
        return Err(match status {
            400 | 404 | 413 | 422 => Failure::Shape(reason),
            408 | 429 | 500.. => Failure::Passing(reason),
            _ => Failure::Told(reason),
        });
    }
    let mut reader = BufReader::new(response.body_mut().as_reader());
    let mut line = Vec::new();
    loop {
        line.clear();
        match reader.read_until(b'\n', &mut line) {
            Ok(0) => return Ok(()),
            Ok(_) => {}
            Err(error) => return Err(Failure::Passing(format!("The answer was cut off: {error} / Ответ оборвался: {error}"))),
        }
        if lines.send(Ok(String::from_utf8_lossy(&line).into_owned())).is_err() {
            return Ok(());
        }
    }
}

// --- `kvist-session --btw` -------------------------------------------------------

/// Everything on stdout, one JSON object per line; the core that started the program sorts out what is its own.
struct Printed;

impl Outlet for Printed {
    fn show(&self, event: &Object) {
        use std::io::Write;
        let mut out = std::io::stdout().lock();
        let _ = writeln!(out, "{}", Value::Object(event.clone()).to_compact()).and_then(|()| out.flush());
    }

    fn tell_core(&self, message: &Object) {
        self.show(message);
    }
}

/// One question for a core without the gateway: the first line of stdin is the question and what goes on now,
/// `{"workspace", "session", "question", "running", "thinking", "earlier": [{"question", "answer"}]}`; any later
/// line, or the end of the input, stops the answer.
pub fn run_once() -> Option<()> {
    let mut first = String::new();
    std::io::stdin().lock().read_line(&mut first).ok()?;
    let Value::Object(asked) = json::parse(&first)? else { return None };
    let btw = Btw::new(PathBuf::from(text_of(&asked, "workspace")), Box::new(Printed));
    let session = text_of(&asked, "session");
    let running = asked.get("running").is_some_and(Value::is_true);
    btw.set_now(session, Moment { running, thinking: text_of(&asked, "thinking").to_string() });
    for exchange in asked.get("earlier").and_then(Value::as_array).unwrap_or_default().iter().filter_map(Value::as_object) {
        btw.remember(session, Exchange { question: text_of(exchange, "question").to_string(), answer: text_of(exchange, "answer").to_string() });
    }
    let answering = btw.ask(text_of(&asked, "question"));
    let stopped = Arc::clone(&btw);
    thread::spawn(move || {
        let _ = std::io::stdin().lock().read_line(&mut String::new());
        for stop in held(&stopped.stops).values() {
            stop.store(true, Ordering::Relaxed);
        }
    });
    answering.join().ok()
}
