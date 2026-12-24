//! Where a side question is sent and with which key.
//!
//! Both come from the person's own config by the provider's name, never from the workspace: a `.kvist` folder can
//! arrive with someone else's repository, and an address written there would be a way to be sent the person's key.

use crate::btw::context::text_of;
use crate::btw::wire::Protocol;
use crate::catalog;
use crate::http;
use crate::json::{self, Object, Value};
use crate::providers::{self, CHATGPT, CUSTOM_PREFIX, OLLAMA, OPENAI};
use crate::user_config::{self, stripped_text};

const PLAN_URL: &str = "https://api.openai.com/v1";
const ANTHROPIC_HOST: &str = "api.anthropic.com";
const SESSION_PLACEHOLDER: &str = "{session}";
/// A token this close to its end is renewed first (`chatgpt_auth.access_token`).
const EXPIRY_MARGIN: f64 = 60.0;

#[derive(Debug, PartialEq)]
pub struct Target {
    pub url: String,
    pub headers: Vec<(String, String)>,
    /// Anthropic's own endpoint: it takes cache breakpoints, a gateway may refuse them.
    pub anthropic_direct: bool,
}

#[derive(Debug, PartialEq)]
pub enum Refusal {
    /// The ChatGPT token has run out; the core renews it.
    PlanTokenExpired,
    Told(String),
}

fn missing_key(provider: &str) -> Refusal {
    let label = providers::label(provider);
    Refusal::Told(format!("{label} API key is missing. / Нет ключа API для {label}."))
}

fn plan_token(config: &Object, now: f64) -> Result<String, Refusal> {
    let signed_out = || Refusal::Told("Continue with ChatGPT first. / Сначала войди через ChatGPT.".to_string());
    let store = config.get("chatgpt_oauth").and_then(Value::as_object).ok_or_else(signed_out)?;
    let accounts = store.get("accounts").and_then(Value::as_object).ok_or_else(signed_out)?;
    let account = accounts.get(text_of(store, "active")).and_then(Value::as_object).ok_or_else(signed_out)?;
    let token = text_of(account, "access_token");
    if token.is_empty() || account.get("expires_at").and_then(Value::as_float).unwrap_or(0.0) <= now + EXPIRY_MARGIN {
        return Err(Refusal::PlanTokenExpired);
    }
    Ok(token.to_string())
}

/// (base URL, key) of a provider that is reached with a key.
fn address(config: &Object, provider: &str, model: &str) -> Result<(String, String), Refusal> {
    if let Some(name) = provider.strip_prefix(CUSTOM_PREFIX) {
        let entry = config.get(user_config::CUSTOM_PROVIDERS_KEY).and_then(Value::as_object).and_then(|all| all.get(name));
        let entry = entry.and_then(Value::as_object).ok_or_else(|| missing_key(provider))?;
        let url = stripped_text(entry.get("base_url")).ok_or_else(|| missing_key(provider))?;
        return Ok((url, stripped_text(entry.get("api_key")).unwrap_or_default()));
    }
    if provider == "freeflow" {
        let backend = if providers::required_secret_keys(provider, &[model.to_string()]).iter().any(|key| key.starts_with("groq")) { "groq" } else { "gemini" };
        let key = catalog::text(&["freeflow", &format!("{backend}_api_key_key")]);
        let key = user_config::resolve_secret(config, key).ok_or_else(|| missing_key(provider))?;
        return Ok((catalog::text(&["freeflow", &format!("{backend}_base_url")]).to_string(), key));
    }
    let key = match user_config::resolve_secret(config, providers::field(provider, "api_key_key")) {
        Some(key) => key,
        None if provider == OLLAMA => "ollama".to_string(),
        None => return Err(missing_key(provider)),
    };
    if provider == OPENAI {
        return Ok((http::default_openai_base_url(), key));
    }
    let url_key = providers::base_url_key(provider);
    let own = if url_key.is_empty() { None } else { user_config::resolve_secret(config, url_key) };
    let url = own.unwrap_or_else(|| providers::field(provider, "default_base_url").to_string());
    if url.is_empty() {
        return Err(Refusal::Told(format!("{0} has no base URL configured. / Для {0} не указан адрес.", providers::label(provider))));
    }
    Ok((url, key))
}

fn set_header(headers: &mut Vec<(String, String)>, name: &str, value: &str) {
    headers.retain(|(known, _)| !known.eq_ignore_ascii_case(name));
    headers.push((name.to_string(), value.to_string()));
}

fn add_configured(headers: &mut Vec<(String, String)>, configured: Option<&Value>, session: &str) {
    for (name, value) in configured.and_then(Value::as_object).into_iter().flat_map(Object::iter) {
        if let Some(value) = stripped_text(Some(value)) {
            set_header(headers, name.trim(), &value.replace(SESSION_PLACEHOLDER, session));
        }
    }
}

/// `card` names the provider, the model and the conversation; `now` is the time in epoch seconds.
pub fn target(config: &Object, card: &Object, protocol: Protocol, now: f64) -> Result<Target, Refusal> {
    let provider = providers::normalize(text_of(card, "provider"));
    let session = text_of(card, "session_id");
    let mut headers = vec![("Accept".to_string(), "text/event-stream".to_string())];
    if provider == CHATGPT {
        let thread = text_of(card, "thread");
        set_header(&mut headers, "Authorization", &format!("Bearer {}", plan_token(config, now)?));
        for name in ["session-id", "thread-id", "x-client-request-id"] {
            set_header(&mut headers, name, thread);
        }
        set_header(&mut headers, "User-Agent", http::OPENAI_USER_AGENT);
        return Ok(Target { url: format!("{PLAN_URL}{}", Protocol::ChatGpt.path()), headers, anthropic_direct: false });
    }
    let (base, key) = address(config, &provider, text_of(card, "model"))?;
    let base = base.trim_end_matches('/');
    let url = format!("{base}{}", protocol.path());
    let mut anthropic_direct = false;
    if protocol == Protocol::Anthropic {
        set_header(&mut headers, "x-api-key", &key);
        set_header(&mut headers, "anthropic-version", http::ANTHROPIC_VERSION);
        set_header(&mut headers, "User-Agent", http::ANTHROPIC_USER_AGENT);
        // Which part of Kvist asks, as `llm_clients.request_session_headers` says it for the others.
        set_header(&mut headers, "x-kvist-agent", "btw");
        set_header(&mut headers, "x-kvist-session-id", session);
        let host = base.split("//").last().unwrap_or(base).split(['/', ':']).next().unwrap_or_default();
        anthropic_direct = host.eq_ignore_ascii_case(ANTHROPIC_HOST);
    } else {
        set_header(&mut headers, "Authorization", &format!("Bearer {key}"));
        set_header(&mut headers, "User-Agent", http::OPENAI_USER_AGENT);
    }
    if provider == "omniroute" {
        let own = user_config::resolve_secret(config, "omniroute_headers").and_then(|text| json::parse(&text));
        add_configured(&mut headers, own.as_ref(), session);
    }
    // The question continues the main conversation word for word, so it goes under the same id: that is where the
    // gateway keeps the cached beginning. Other side calls have prompts of their own, and ids of their own.
    if provider == "opencode-go" {
        set_header(&mut headers, "x-opencode-session", session);
    }
    if let Some(name) = provider.strip_prefix(CUSTOM_PREFIX) {
        let all = config.get(user_config::CUSTOM_PROVIDERS_KEY).and_then(Value::as_object);
        add_configured(&mut headers, all.and_then(|all| all.get(name)?.as_object()?.get("headers")), session);
    }
    let extra = config.get("provider_headers").and_then(Value::as_object).and_then(|all| all.get(&provider));
    add_configured(&mut headers, extra, session);
    if protocol == Protocol::Anthropic && text_of(card, "late_tools") == "anthropic" {
        let own = headers.iter().find(|(name, _)| name.eq_ignore_ascii_case("anthropic-beta")).map(|(_, value)| value.clone());
        let betas = [own.as_deref(), Some("inline-tools-2026-09-15")].into_iter().flatten().collect::<Vec<_>>().join(",");
        set_header(&mut headers, "anthropic-beta", &betas);
    }
    Ok(Target { url, headers, anthropic_direct })
}
