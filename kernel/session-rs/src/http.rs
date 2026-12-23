//! The two network requests a config operation makes: a provider's `/models`
//! catalog and the check of an OpenAI key, as the OpenAI and Anthropic SDKs
//! make them for the Python core (`fetch_available_models`, `validate_api_key`).

use std::time::Duration;

use crate::json::{self, Value};

/// The SDK's own user agent: some gateways (AnyModel behind Cloudflare) refuse
/// a request that does not look like it.
pub const OPENAI_USER_AGENT: &str = "OpenAI/Python 3.19.2";
pub const ANTHROPIC_USER_AGENT: &str = "Anthropic/Python 0.84.0";
pub const ANTHROPIC_VERSION: &str = "2023-06-01";

#[derive(Clone, Copy, PartialEq)]
pub enum Protocol {
    OpenAi,
    Anthropic,
}

pub struct Endpoint {
    pub protocol: Protocol,
    pub base_url: String,
    pub api_key: String,
    pub label: String,
}

pub enum Failure {
    /// The endpoint answered with this HTTP status.
    Status(u16, String),
    /// No answer: the connection failed or timed out.
    Transport(String),
}

impl Failure {
    /// Worded like the SDK's exception text.
    pub fn text(&self) -> String {
        match self {
            Failure::Status(code, body) => format!("Error code: {code} - {body}"),
            Failure::Transport(reason) => reason.clone(),
        }
    }
}

fn agent() -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_connect(Some(Duration::from_secs(10)))
        .timeout_global(Some(Duration::from_secs(60)))
        .http_status_as_error(false)
        .build()
        .into()
}

fn get(url: &str, headers: &[(&str, &str)]) -> Result<String, Failure> {
    let agent = agent();
    // The SDKs retry a call once when it gets no answer or a server error.
    let mut outcome = None;
    for _ in 0..2 {
        let mut request = agent.get(url);
        for (name, value) in headers {
            request = request.header(*name, *value);
        }
        outcome = Some(match request.call() {
            Ok(mut response) => {
                let status = response.status().as_u16();
                let body = response.body_mut().read_to_string().unwrap_or_default();
                if status < 300 {
                    return Ok(body);
                }
                let failure = Failure::Status(status, body);
                if status != 429 && status < 500 {
                    return Err(failure);
                }
                failure
            }
            Err(ureq::Error::Timeout(_)) => Failure::Transport("Request timed out.".to_string()),
            Err(_) => Failure::Transport("Connection error.".to_string()),
        });
    }
    Err(outcome.expect("one attempt was made"))
}

/// Where an OpenAI client with no base URL of its own sends requests.
pub fn default_openai_base_url() -> String {
    let from_env = std::env::var("OPENAI_BASE_URL").unwrap_or_default();
    if from_env.is_empty() { crate::catalog::text(&["core_providers", "openai", "default_base_url"]).to_string() } else { from_env }
}

/// The model ids an endpoint's `/models` lists (entries with an `id`, or bare ids).
pub fn model_ids(endpoint: &Endpoint) -> Result<Vec<String>, Failure> {
    let base = endpoint.base_url.trim_end_matches('/');
    let body = match endpoint.protocol {
        Protocol::OpenAi => {
            let bearer = format!("Bearer {}", endpoint.api_key);
            get(&format!("{base}/models"), &[("Authorization", &bearer), ("User-Agent", OPENAI_USER_AGENT), ("Accept", "application/json")])?
        }
        Protocol::Anthropic => get(
            &format!("{base}/v1/models?limit=1000"),
            &[
                ("x-api-key", &endpoint.api_key),
                ("anthropic-version", ANTHROPIC_VERSION),
                ("User-Agent", ANTHROPIC_USER_AGENT),
                ("Accept", "application/json"),
            ],
        )?,
    };
    let parsed = json::parse(&body);
    let entries = match &parsed {
        Some(Value::Object(page)) => page.get("data").and_then(Value::as_array).unwrap_or_default(),
        Some(Value::Array(items)) => items.as_slice(),
        _ => return Err(Failure::Transport(format!("Unexpected answer from {base}/models"))),
    };
    let ids = entries.iter().filter_map(|entry| match entry {
        Value::String(id) => Some(id.as_str()),
        Value::Object(entry) => entry.get("id").and_then(Value::as_str),
        _ => None,
    });
    Ok(ids.map(crate::pytext::strip).filter(|id| !id.is_empty()).map(str::to_string).collect())
}
