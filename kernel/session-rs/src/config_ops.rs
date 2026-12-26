//! `--config-op` and `--config-info`: the saved provider, models, role, effort,
//! custom providers and API settings, answered exactly as `kernel/main.py` answers
//! them (docs/UI_API.md, "Headless config operations").
//!
//! A ChatGPT sign-in opens a browser and runs an OAuth exchange; that stays with
//! the Python core, and a request for it is handed back (`Served::Python`).

use crate::catalog;
use crate::config_info::{self, clean_headers, clean_models};
use crate::error::{OpError, Result};
use crate::http::{self, Endpoint, Failure, Protocol};
use crate::json::{self, Object, Value};
use crate::model_names::model_name;
use crate::providers::{self, CHATGPT, CLAUDE_AGENT, CUSTOM_PREFIX, OPENAI};
use crate::pytext;
use crate::redaction;
use crate::user_config::{self, py_str, resolve_secret};

pub const CONFIG_OPS: [&str; 13] = [
    "get-config",
    "claude-agent-login",
    "claude-agent-logout",
    "set-provider",
    "list-models",
    "add-custom-provider",
    "delete-custom-provider",
    "get-api-settings",
    "update-api-settings",
    "set-effort",
    "set-role",
    "set-models",
    "full-reset",
];

pub enum Served {
    Here(Object),
    /// The Python core serves this request (exit code 3, nothing printed).
    Python,
}

fn pairs(entries: Vec<(&str, Value)>) -> Object {
    Object::from_pairs(entries.into_iter().map(|(key, value)| (key.to_string(), value)).collect())
}

fn invalid(text: impl Into<String>) -> OpError {
    OpError::Invalid(text.into())
}

/// `str(raw.get(key, "")).strip() if isinstance(raw, dict) else ""`.
fn payload_text(raw: &Value, key: &str) -> String {
    match raw.as_object() {
        Some(object) => pytext::strip(&match object.get(key) {
            None => String::new(),
            value => py_str(value),
        })
        .to_string(),
        None => String::new(),
    }
}

pub fn run(op: &str, payload: &str) -> Result<Served> {
    if op == "get-config" {
        return config_info::build().map(Served::Here);
    }
    let text = pytext::strip(payload);
    let raw = if text.is_empty() { Value::Null } else { json::parse(text).ok_or_else(|| invalid("The payload is not valid JSON."))? };
    let served = match op {
        "claude-agent-login" | "claude-agent-logout" => return Ok(Served::Python),
        "set-provider" => return set_provider(&raw),
        "list-models" => return list_models(&raw),
        "add-custom-provider" => add_custom_provider(&raw)?,
        "delete-custom-provider" => delete_custom_provider(&raw)?,
        "get-api-settings" => get_api_settings()?,
        "update-api-settings" => update_api_settings(&raw)?,
        "set-effort" => set_choice(&raw, "level", "effort", &catalog::texts(&["effort", "levels"]), "Effort", user_config::REASONING_EFFORT_KEY)?,
        "set-role" => set_choice(&raw, "role", "role", &catalog::texts(&["agent_roles"]), "Role", user_config::ROLE_SELECTION_KEY)?,
        "set-models" => set_models(&raw)?,
        "full-reset" => {
            user_config::replace(&Object::new())?;
            pairs(vec![("ok", Value::Bool(true))])
        }
        _ => return Err(invalid(format!("Unknown config operation: {}", pytext::repr(op)))),
    };
    Ok(Served::Here(served))
}

// --- Provider and key ---------------------------------------------------------------

/// `validate_api_key`: an OpenAI key is checked against the OpenAI API before it is saved.
fn check_openai_key(api_key: &str) -> Result<()> {
    let endpoint = Endpoint { protocol: Protocol::OpenAi, base_url: http::default_openai_base_url(), api_key: api_key.to_string(), label: String::new() };
    match http::model_ids(&endpoint) {
        Ok(_) => Ok(()),
        Err(Failure::Status(401, _)) => Err(OpError::Os("Invalid OpenAI API key.".to_string())),
        Err(_) => Err(OpError::Os("Failed to validate OpenAI API key.".to_string())),
    }
}

/// `ensure_provider_credentials(..., save_selection=True)` with the key given up front.
fn save_credentials(provider: &str, required: &[String], api_key: &str) -> Result<()> {
    let config = user_config::load()?;
    let mut changed: Vec<(String, String)> = vec![(user_config::LLM_PROVIDER_KEY.to_string(), provider.to_string())];
    let keys: Vec<String> = if required.is_empty() && provider == OPENAI { vec!["openai_api_key".to_string()] } else { required.to_vec() };
    for key in &keys {
        // A key already saved (or in the environment) wins over the one typed, as in the terminal wizard.
        let secret = resolve_secret(&config, key).unwrap_or_else(|| api_key.to_string());
        if secret.is_empty() {
            let message = if provider == OPENAI {
                "OpenAI API key is required.".to_string()
            } else {
                format!("{} is required for {}.", user_config::secret_label(key), providers::label(provider))
            };
            return Err(OpError::Os(message));
        }
        let secret = pytext::strip(&secret).to_string();
        if key == "openai_api_key" && provider == OPENAI {
            check_openai_key(&secret)?;
        }
        changed.push((key.clone(), secret));
    }
    let base_url_key = providers::base_url_key(provider);
    if let Some(base_url) = Some(base_url_key).filter(|key| !key.is_empty()).and_then(|key| resolve_secret(&config, key)) {
        changed.push((base_url_key.to_string(), base_url));
    }
    user_config::update(|config| {
        for (key, value) in changed {
            config.set(&key, Value::from(value));
        }
        Ok(())
    })
}

fn save_models(provider: &str, models: &Object) -> Result<()> {
    let kept: Vec<(String, Value)> =
        models.iter().filter_map(|(role, model)| Some((role.clone(), Value::from(pytext::strip(model.as_str()?).to_string())))).filter(|(_, model)| model.as_str() != Some("")).collect();
    user_config::update(|config| {
        let mut all = config.get(user_config::LLM_MODELS_KEY).and_then(Value::as_object).cloned().unwrap_or_default();
        all.set(provider, Value::Object(Object::from_pairs(kept)));
        config.set(user_config::LLM_MODELS_KEY, Value::Object(all));
        Ok(())
    })
}

fn set_provider(raw: &Value) -> Result<Served> {
    let provider = payload_text(raw, "provider");
    let api_key = payload_text(raw, "api_key");
    let model = payload_text(raw, "model");
    if provider.is_empty() {
        return Err(invalid("A provider id is required."));
    }
    let normalized = providers::normalize(&provider);
    if matches!(normalized.as_str(), CHATGPT | CLAUDE_AGENT) {
        return Ok(Served::Python);
    }
    if providers::is_custom(&normalized) {
        return Err(invalid("Use --config-op add-custom-provider for a custom provider."));
    }
    let (mut models, warnings) = providers::resolve_models(&normalized, &Object::new());
    let roles = providers::model_roles();
    let missing_roles = roles.iter().any(|role| models.get(role).and_then(Value::as_str).is_none_or(str::is_empty));
    if missing_roles {
        if model.is_empty() {
            return Err(invalid(format!("{} has no default models; a model id is required.", providers::label(&normalized))));
        }
        models = pairs(roles.iter().map(|role| (*role, Value::from(model.as_str()))).collect());
    }
    let chosen: Vec<String> = models.iter().filter_map(|(_, model)| model.as_str().map(str::to_string)).collect();
    save_credentials(&normalized, &providers::required_secret_keys(&normalized, &chosen), &api_key)?;
    if missing_roles {
        save_models(&normalized, &models)?;
    }
    Ok(Served::Here(pairs(vec![
        ("ok", Value::Bool(true)),
        ("provider", Value::from(normalized)),
        ("models", Value::Object(models)),
        ("warnings", Value::Array(warnings.into_iter().map(Value::from).collect())),
        ("info", Value::Object(config_info::build()?)),
    ])))
}

// --- Live model list ----------------------------------------------------------------

/// `_discovery_endpoints` for a key that has not been saved: the provider's default URL.
fn discovery_endpoints(provider: &str, required: &[String], api_key: &str) -> Vec<Endpoint> {
    let endpoint = |protocol, base_url: &str, label: &str| Endpoint { protocol, base_url: base_url.to_string(), api_key: api_key.to_string(), label: label.to_string() };
    if api_key.is_empty() {
        return Vec::new();
    }
    if provider == OPENAI {
        return vec![endpoint(Protocol::OpenAi, &http::default_openai_base_url(), "OpenAI")];
    }
    if provider == "freeflow" {
        let mut found = Vec::new();
        if required.iter().any(|key| key == catalog::text(&["freeflow", "gemini_api_key_key"])) {
            found.push(endpoint(Protocol::OpenAi, catalog::text(&["freeflow", "gemini_base_url"]), "Gemini"));
        }
        if required.iter().any(|key| key == catalog::text(&["freeflow", "groq_api_key_key"])) {
            found.push(endpoint(Protocol::OpenAi, catalog::text(&["freeflow", "groq_base_url"]), "Groq"));
        }
        return found;
    }
    let base_url = providers::field(provider, "default_base_url");
    // A provider with no working default (Databricks: every workspace has its own URL)
    // must never fall through to another vendor's endpoint with this key.
    if base_url.is_empty() {
        return Vec::new();
    }
    let protocol = if provider == "anthropic" { Protocol::Anthropic } else { Protocol::OpenAi };
    vec![endpoint(protocol, base_url, &providers::label(provider))]
}

fn list_models(raw: &Value) -> Result<Served> {
    let provider = payload_text(raw, "provider");
    let api_key = payload_text(raw, "api_key");
    if provider.is_empty() {
        return Err(invalid("A provider id is required."));
    }
    let normalized = providers::normalize(&provider);
    if matches!(normalized.as_str(), CHATGPT | CLAUDE_AGENT) {
        return Ok(Served::Python);
    }
    if api_key.is_empty() {
        return Err(invalid("An API key is required."));
    }
    if providers::is_custom(&normalized) {
        return Err(invalid("Live model listing is not available for custom providers."));
    }
    let required = providers::required_secret_keys(&normalized, &[]);
    let mut models: Vec<String> = Vec::new();
    let mut errors: Vec<String> = Vec::new();
    let mut succeeded = false;
    for endpoint in discovery_endpoints(&normalized, &required, &api_key) {
        match http::model_ids(&endpoint) {
            Ok(ids) => {
                models.extend(ids);
                succeeded = true;
            }
            Err(failure) => errors.push(format!("{}: {}", endpoint.label, redaction::redact_text(&failure.text()))),
        }
    }
    models.sort();
    models.dedup();
    let names = pairs(models.iter().filter(|id| !id.is_empty()).map(|id| (id.as_str(), Value::from(model_name(id, &normalized)))).collect());
    let error = if succeeded || errors.is_empty() {
        Value::Null
    } else {
        Value::from(format!("Could not fetch the model catalog from {} ({}). Using configured models.", providers::label(&normalized), errors.join("; ")))
    };
    Ok(Served::Here(pairs(vec![
        ("ok", Value::Bool(true)),
        ("provider", Value::from(normalized)),
        ("models", Value::Array(models.into_iter().map(Value::from).collect())),
        ("model_names", Value::Object(names)),
        ("error", error),
    ])))
}

// --- Custom providers ---------------------------------------------------------------

/// Python's `str.title()`: a letter after a non-letter starts a word.
fn title(text: &str) -> String {
    let mut titled = String::with_capacity(text.len());
    let mut after_letter = false;
    for character in text.chars() {
        let cased = character.is_lowercase() || character.is_uppercase();
        if cased && !after_letter {
            titled.extend(character.to_uppercase());
        } else if cased {
            titled.extend(character.to_lowercase());
        } else {
            titled.push(character);
        }
        after_letter = cased;
    }
    titled
}

/// `str(payload.get(key, default))` for a payload object.
fn field_or(payload: &Object, key: &str, default: &str) -> String {
    match payload.get(key) {
        None => default.to_string(),
        value => py_str(value),
    }
}

/// `str(payload.get(key) or "")`.
fn truthy_text(payload: &Object, key: &str) -> String {
    match payload.get(key) {
        Some(value) if value.is_truthy() => py_str(Some(value)),
        _ => String::new(),
    }
}

/// `normalize_custom_provider_payload` + `save_custom_provider`'s normalization.
fn custom_provider_entry(raw: &Value) -> Result<(String, Object)> {
    let payload = raw.as_object().ok_or_else(|| invalid("Custom-provider payload must be an object."))?;
    let name = pytext::strip(&truthy_text(payload, "name")).to_lowercase();
    if name.is_empty() {
        return Err(invalid("Provider ID cannot be empty."));
    }
    if !name.chars().all(|character| character.is_lowercase() || character.is_ascii_digit() || character == '-' || character == '_') {
        return Err(invalid("Provider ID may contain only lowercase letters, digits, '-' and '_'."));
    }
    let protocol = pytext::strip(&field_or(payload, "protocol", "openai")).to_lowercase();
    let protocol = if protocol.is_empty() { "openai".to_string() } else { protocol };
    if protocol != "openai" && protocol != "anthropic" {
        return Err(invalid("Protocol must be 'openai' or 'anthropic'."));
    }
    let label = pytext::strip(&field_or(payload, "label", "")).to_string();
    let label = if label.is_empty() { title(&name.replace(['-', '_'], " ")) } else { label };
    let base_url = pytext::strip(&truthy_text(payload, "base_url")).to_string();
    if base_url.is_empty() {
        return Err(invalid("Base URL cannot be empty."));
    }
    let base_url = if base_url.starts_with("http://") || base_url.starts_with("https://") { base_url } else { format!("https://{base_url}") };
    let api_key = pytext::strip(&field_or(payload, "api_key", "")).to_string();
    let given_models = payload.get("models").and_then(Value::as_object).cloned().unwrap_or_default();
    let mut models = Object::new();
    for role in providers::model_roles() {
        let model = pytext::strip(&field_or(&given_models, role, "")).to_string();
        if model.is_empty() {
            return Err(invalid(format!("Model ID for the {role} role cannot be empty.")));
        }
        models.set(role, Value::from(model));
    }
    let mut entry = pairs(vec![
        ("label", Value::from(label)),
        ("protocol", Value::from(protocol)),
        ("base_url", Value::from(base_url.trim_end_matches('/'))),
        ("api_key", Value::from(api_key)),
        ("models", Value::Object(clean_models(Some(&Value::Object(models))))),
        ("streaming", Value::Bool(payload.get("streaming").is_some_and(Value::is_truthy))),
    ]);
    let headers = clean_headers(payload.get("headers").filter(|headers| headers.is_truthy()));
    if !headers.is_empty() {
        entry.set("headers", Value::Object(headers));
    }
    Ok((name, entry))
}

fn custom_provider_answer(name: &str) -> Result<Object> {
    Ok(pairs(vec![
        ("ok", Value::Bool(true)),
        ("provider_id", Value::from(format!("{CUSTOM_PREFIX}{name}"))),
        ("info", Value::Object(config_info::build()?)),
    ]))
}

fn add_custom_provider(raw: &Value) -> Result<Object> {
    let (name, entry) = custom_provider_entry(raw)?;
    user_config::update(|config| {
        let mut all = config.get(user_config::CUSTOM_PROVIDERS_KEY).and_then(Value::as_object).cloned().unwrap_or_default();
        all.set(&name, Value::Object(entry));
        config.set(user_config::CUSTOM_PROVIDERS_KEY, Value::Object(all));
        Ok(())
    })?;
    custom_provider_answer(&name)
}

fn delete_custom_provider(raw: &Value) -> Result<Object> {
    let name = payload_text(raw, "name");
    let not_found = || invalid(format!("Custom provider {} not found.", pytext::repr(&name)));
    if name.is_empty() {
        return Err(not_found());
    }
    let mut deleted = false;
    user_config::update(|config| {
        let Some(all) = config.get(user_config::CUSTOM_PROVIDERS_KEY).and_then(Value::as_object) else {
            return Ok(());
        };
        if all.get(&name).is_none() {
            return Ok(());
        }
        let kept = all.iter().filter(|(key, _)| *key != name).cloned().collect();
        config.set(user_config::CUSTOM_PROVIDERS_KEY, Value::Object(Object::from_pairs(kept)));
        deleted = true;
        Ok(())
    })?;
    if !deleted {
        return Err(not_found());
    }
    custom_provider_answer(&name)
}

// --- Effort, role, models -----------------------------------------------------------

fn set_choice(raw: &Value, field: &str, answer: &str, allowed: &[&str], noun: &str, config_key: &str) -> Result<Object> {
    let chosen = pytext::casefold(&payload_text(raw, field));
    if !allowed.contains(&chosen.as_str()) {
        return Err(invalid(format!("{noun} must be one of: {}", allowed.join(", "))));
    }
    user_config::update(|config| {
        config.set(config_key, Value::from(chosen.as_str()));
        Ok(())
    })?;
    Ok(pairs(vec![("ok", Value::Bool(true)), (answer, Value::from(chosen))]))
}

fn set_models(raw: &Value) -> Result<Object> {
    let provider = payload_text(raw, "provider");
    if provider.is_empty() {
        return Err(invalid("A provider id is required."));
    }
    let normalized = providers::normalize(&provider);
    if providers::is_custom(&normalized) {
        return Err(invalid("Use --config-op add-custom-provider for a custom provider."));
    }
    let Some(given) = raw.as_object().and_then(|payload| payload.get("models")).and_then(Value::as_object) else {
        return Err(invalid("Expected a JSON object with models by role."));
    };
    let models = pairs(
        providers::model_roles()
            .into_iter()
            .map(|role| {
                let model = given.get(role).filter(|model| model.is_truthy()).map(|model| py_str(Some(model))).unwrap_or_default();
                (role, Value::from(pytext::strip(&model).to_string()))
            })
            .collect(),
    );
    save_models(&normalized, &models)?;
    Ok(pairs(vec![
        ("ok", Value::Bool(true)),
        ("provider", Value::from(normalized)),
        ("models", Value::Object(models)),
        ("info", Value::Object(config_info::build()?)),
    ]))
}

// --- API settings -------------------------------------------------------------------

struct Setting {
    entry: &'static Object,
}

impl Setting {
    fn all() -> Vec<Setting> {
        let settings = catalog::value(&["api_settings"]).as_array().unwrap_or_default();
        settings.iter().filter_map(Value::as_object).map(|entry| Setting { entry }).collect()
    }

    fn text(&self, key: &str) -> &'static str {
        self.entry.get(key).and_then(Value::as_str).unwrap_or_default()
    }

    fn number(&self, key: &str) -> f64 {
        self.entry.get(key).and_then(Value::as_float).unwrap_or_default()
    }

    fn is_int(&self) -> bool {
        self.text("kind") == "int"
    }

    /// `_format_number`.
    fn format_number(&self, value: f64) -> String {
        if self.is_int() {
            return group_thousands(value.trunc() as i64);
        }
        let rounded = round2(value);
        if rounded == rounded.trunc() { format!("{}", rounded as i64) } else { Value::float(rounded).to_compact() }
    }

    fn range_hint(&self) -> String {
        let unit = match self.text("unit") {
            "" => String::new(),
            unit => format!(" {unit}"),
        };
        let message = format!(
            "{} must be between {} and {}{unit}",
            self.text("label"),
            self.format_number(self.number("minimum")),
            self.format_number(self.number("maximum"))
        );
        match self.text("zero_label") {
            "" => format!("{message}."),
            zero => format!("{message}, or 0 for {zero}."),
        }
    }

    /// `coerce_value`: a valid stored value, or why it is refused.
    fn coerce(&self, value: &Value) -> Result<Value> {
        let label = self.text("label");
        if self.text("kind") == "bool" {
            return match value {
                Value::Bool(_) => Ok(value.clone()),
                _ => Err(invalid(format!("{label} must be true or false."))),
            };
        }
        let Some(number) = (match value {
            Value::Number(_) => value.as_float(),
            _ => None,
        }) else {
            return Err(invalid(format!("{label} must be a number.")));
        };
        if !self.text("zero_label").is_empty() && number == 0.0 {
            return Ok(if self.is_int() { Value::from(0_i64) } else { Value::float(0.0) });
        }
        if number < self.number("minimum") || number > self.number("maximum") || number.is_nan() {
            return Err(invalid(self.range_hint()));
        }
        Ok(if self.is_int() { Value::from(number.round_ties_even() as i64) } else { Value::float(round2(number)) })
    }
}

/// `round(number, 2)`.
fn round2(number: f64) -> f64 {
    (number * 100.0).round_ties_even() / 100.0
}

/// `f"{value:,}".replace(",", " ")`.
fn group_thousands(value: i64) -> String {
    let digits = value.unsigned_abs().to_string();
    let mut grouped = String::new();
    for (index, digit) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index).is_multiple_of(3) {
            grouped.push(' ');
        }
        grouped.push(digit);
    }
    if value < 0 { format!("-{grouped}") } else { grouped }
}

/// `load_api_settings`: shipped defaults overlaid with valid saved values.
fn load_api_settings(config: &Object) -> Vec<(Setting, Value)> {
    let saved = config.get(user_config::API_SETTINGS_KEY).and_then(Value::as_object);
    Setting::all()
        .into_iter()
        .map(|setting| {
            let stored = saved.and_then(|saved| saved.get(setting.text("key"))).filter(|value| matches!(value, Value::Bool(_) | Value::Number(_)));
            let value = stored.and_then(|value| setting.coerce(value).ok()).unwrap_or_else(|| setting.entry.get("default").cloned().unwrap_or(Value::Null));
            (setting, value)
        })
        .collect()
}

fn get_api_settings() -> Result<Object> {
    let config = user_config::load()?;
    let mut settings = Vec::new();
    for (setting, value) in load_api_settings(&config) {
        let mut entry = Object::new();
        for key in ["key", "label", "description", "kind", "default"] {
            entry.set(key, setting.entry.get(key).cloned().unwrap_or(Value::Null));
        }
        entry.set("value", value);
        entry.set("unit", Value::from(setting.text("unit")));
        for key in ["minimum", "maximum", "zero_label"] {
            if let Some(found) = setting.entry.get(key).filter(|found| found.is_truthy()) {
                entry.set(key, found.clone());
            }
        }
        let env_var = setting.text("env_var");
        if !env_var.is_empty() {
            entry.set("env_var", Value::from(env_var));
            if let Some(found) = std::env::var_os(env_var) {
                entry.set("env_override", Value::from(found.to_string_lossy().into_owned()));
            }
        }
        settings.push(Value::Object(entry));
    }
    Ok(pairs(vec![("ok", Value::Bool(true)), ("settings", Value::Array(settings))]))
}

/// Python's `==` between two stored values: `2 == 2.0`, `True == 1`.
fn same_value(left: &Value, right: &Value) -> bool {
    match (left.as_float(), right.as_float()) {
        (Some(left), Some(right)) => left == right,
        _ => left == right,
    }
}

fn update_api_settings(raw: &Value) -> Result<Object> {
    let Some(given) = raw.as_object() else {
        return Err(invalid("Expected a JSON object with setting keys and values."));
    };
    let mut values = load_api_settings(&user_config::load()?);
    for (setting, value) in &mut values {
        if let Some(new) = given.get(setting.text("key")) {
            *value = setting.coerce(new)?;
        }
    }
    // A key's absence is what the run reads as "never chosen", so a default is not written.
    let changed: Vec<(String, Value)> = values
        .into_iter()
        .filter(|(setting, value)| !setting.entry.get("default").is_some_and(|default| same_value(default, value)))
        .map(|(setting, value)| (setting.text("key").to_string(), value))
        .collect();
    user_config::update(|config| {
        config.set(user_config::API_SETTINGS_KEY, Value::Object(Object::from_pairs(changed)));
        Ok(())
    })?;
    Ok(pairs(vec![("ok", Value::Bool(true))]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn title_follows_python() {
        assert_eq!(title("my llm2x"), "My Llm2X");
        assert_eq!(title("ollama local"), "Ollama Local");
    }

    #[test]
    fn numbers_are_grouped_like_python() {
        assert_eq!(group_thousands(1234567), "1 234 567");
        assert_eq!(group_thousands(10), "10");
    }
}
