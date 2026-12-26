//! Which providers exist, what each is called and needs, and which models each
//! role resolves to: `kernel/llm/llm_clients.py` and `kernel/config/brand_icons.py`
//! over the shared catalog.

use std::sync::LazyLock;

use regex::Regex;

use crate::catalog;
use crate::json::{Object, Value};
use crate::pytext;

pub const CUSTOM_PREFIX: &str = "custom:";
const CUSTOM_PLACEHOLDER: &str = "custom";
pub const OPENAI: &str = "openai";
pub const CLAUDE_AGENT: &str = "claude-agent";
pub const CHATGPT: &str = "chatgpt";
const FREEFLOW: &str = "freeflow";
const OMNIROUTE: &str = "omniroute";
const OPENROUTER: &str = "openrouter";
const ANTHROPIC: &str = "anthropic";
const DEEPSEEK: &str = "deepseek";
/// The manual-tier provider with curated models and defaults; Moonshot and Gemini have curated models without defaults.
const KIMI: &str = "kimi";
const MOONSHOT: &str = "moonshot";
const GEMINI: &str = "gemini";
/// The person's own server: it asks for no key.
pub const OLLAMA: &str = "ollama";

pub fn model_roles() -> Vec<&'static str> {
    catalog::texts(&["model_roles"])
}

fn core(provider: &str) -> Option<&'static Object> {
    catalog::object(&["core_providers"]).get(provider).and_then(Value::as_object)
}

pub fn manual(provider: &str) -> Option<&'static Object> {
    catalog::object(&["manual_providers"]).get(provider).and_then(Value::as_object)
}

/// A field of a provider's catalog entry (core or manual tier).
pub fn field(provider: &str, key: &str) -> &'static str {
    core(provider).or_else(|| manual(provider)).and_then(|entry| entry.get(key)).and_then(Value::as_str).unwrap_or_default()
}

pub fn is_custom(provider: &str) -> bool {
    provider.starts_with(CUSTOM_PREFIX)
}

pub fn custom_name(provider: &str) -> &str {
    provider.strip_prefix(CUSTOM_PREFIX).unwrap_or_default()
}

/// `normalize_provider`: a known id or alias, a custom id, or OpenAI.
pub fn normalize(provider: &str) -> String {
    let candidate = pytext::strip(provider).to_lowercase();
    if core(&candidate).is_some() || manual(&candidate).is_some() {
        return candidate;
    }
    if let Some(target) = catalog::object(&["provider_aliases"]).get(&candidate).and_then(Value::as_str) {
        return target.to_string();
    }
    if candidate.starts_with(CUSTOM_PREFIX) || candidate == CUSTOM_PLACEHOLDER {
        return candidate;
    }
    OPENAI.to_string()
}

pub fn label(provider: &str) -> String {
    let normalized = normalize(provider);
    if is_custom(&normalized) {
        return format!("Custom: {}", custom_name(&normalized));
    }
    match field(&normalized, "label") {
        "" => "OpenAI".to_string(),
        label => label.to_string(),
    }
}

/// The providers a picker lists, in catalog order, then the rest of the manual tier.
pub fn listed() -> Vec<&'static str> {
    let first = catalog::texts(&["listed_first"]);
    let rest = catalog::entries(&["manual_providers"]).map(|(id, _)| id).filter(|id| !first.contains(id));
    first.iter().copied().chain(rest.collect::<Vec<_>>()).collect()
}

/// Providers whose models the person types: no defaults, no option list.
fn takes_typed_models(provider: &str) -> bool {
    provider == OMNIROUTE || (manual(provider).is_some() && provider != KIMI) || is_custom(provider)
}

fn validates_like_omniroute(provider: &str) -> bool {
    provider == OMNIROUTE || provider == OPENROUTER || manual(provider).is_some()
}

/// `validate_omniroute_model_id`: why a model id is refused, or `None`.
fn omniroute_model_error(model: &str) -> Option<&'static str> {
    let candidate = pytext::strip(model);
    if candidate.is_empty() {
        return Some("Model id cannot be empty");
    }
    if candidate == "auto" {
        return None;
    }
    if candidate.chars().any(|character| "\n\r\t\"'\\`".contains(character)) {
        return Some("Model id contains forbidden characters");
    }
    if candidate.starts_with("http://") || candidate.starts_with("https://") {
        return Some("Model id cannot be a URL");
    }
    if candidate.contains('/') {
        for part in candidate.split('/') {
            if part.is_empty() {
                return Some("Model id cannot have empty path segments");
            }
            if pytext::strip(part) != part {
                return Some("Model id segments cannot have leading/trailing whitespace");
            }
        }
    }
    candidate.contains(' ').then_some("Model id cannot contain whitespace")
}

/// `normalize_model_name`: FreeFlow's aliases; every other provider keeps the id as typed.
fn normalize_model(provider: &str, model: &str) -> String {
    let candidate = pytext::strip(model);
    if candidate.is_empty() || provider != FREEFLOW {
        return candidate.to_string();
    }
    let aliases = catalog::object(&["freeflow", "aliases"]);
    aliases.get(&pytext::casefold(candidate)).and_then(Value::as_str).unwrap_or(candidate).to_string()
}

/// `infer_freeflow_backend`: "gemini", "groq" or nothing.
fn freeflow_backend(model: &str) -> Option<&'static str> {
    let candidate = pytext::casefold(&normalize_model(FREEFLOW, model));
    if candidate.starts_with("gemini-") {
        return Some("gemini");
    }
    let prefixes = catalog::texts(&["freeflow", "groq_prefixes"]);
    prefixes.iter().any(|prefix| candidate.starts_with(prefix)).then_some("groq")
}

fn is_supported(provider: &str, model: &str) -> bool {
    if [OPENAI, CHATGPT, CLAUDE_AGENT, ANTHROPIC, DEEPSEEK].contains(&provider) {
        return true;
    }
    if validates_like_omniroute(provider) {
        return omniroute_model_error(model).is_none();
    }
    if is_custom(provider) {
        return !pytext::strip(model).is_empty();
    }
    freeflow_backend(model).is_some()
}

fn is_deprecated(provider: &str, model: &str) -> bool {
    provider == FREEFLOW && catalog::texts(&["freeflow", "deprecated"]).contains(&normalize_model(provider, model).as_str())
}

fn configured_model(role: &str, saved: &Object) -> String {
    let env_name = catalog::text(&["role_env", role]);
    let from_env = std::env::var(env_name).unwrap_or_default();
    match pytext::strip(&from_env) {
        "" => saved.get(role).and_then(Value::as_str).map(pytext::strip).unwrap_or_default().to_string(),
        value => value.to_string(),
    }
}

/// `resolve_models_for_provider`: the model per role (a role may stay unresolved
/// for a provider without defaults) and the warnings, in English.
pub fn resolve_models(provider: &str, saved: &Object) -> (Object, Vec<String>) {
    let mut resolved = Object::new();
    let mut warnings = Vec::new();
    if takes_typed_models(provider) || provider == OPENROUTER {
        for role in model_roles() {
            let configured = configured_model(role, saved);
            if configured.is_empty() {
                continue;
            }
            let model = normalize_model(provider, &configured);
            if is_supported(provider, &model) {
                resolved.set(role, Value::from(model));
            } else {
                let reason = omniroute_model_error(&model).map_or("None", |reason| reason);
                warnings.push(format!("Model '{configured}' for role {role} is invalid: {reason}"));
            }
        }
        return (resolved, warnings);
    }
    let label = label(provider);
    for role in model_roles() {
        let fallback = catalog::text(&["model_defaults", provider, role]);
        let configured = configured_model(role, saved);
        if configured.is_empty() {
            resolved.set(role, Value::from(fallback));
            continue;
        }
        let model = normalize_model(provider, &configured);
        if is_deprecated(provider, &model) {
            warnings.push(format!("Model '{configured}' is no longer supported by {label}. Using '{fallback}' for role {role}."));
            resolved.set(role, Value::from(fallback));
        } else if is_supported(provider, &model) {
            resolved.set(role, Value::from(model));
        } else {
            warnings.push(format!("Model '{configured}' is not supported by {label}. Using '{fallback}' for role {role}."));
            resolved.set(role, Value::from(fallback));
        }
    }
    (resolved, warnings)
}

/// `get_model_options` without a live catalog: the curated hints, or none for typed models.
pub fn model_options(provider: &str) -> Vec<Value> {
    if takes_typed_models(provider) && ![MOONSHOT, GEMINI].contains(&provider) {
        return Vec::new();
    }
    let options = catalog::object(&["model_options"]).get(provider).and_then(Value::as_array);
    options.unwrap_or_default().to_vec()
}

/// `required_secret_keys_for_provider`.
pub fn required_secret_keys(provider: &str, models: &[String]) -> Vec<String> {
    if matches!(provider, CHATGPT | CLAUDE_AGENT) || is_custom(provider) {
        return Vec::new();
    }
    if provider == OLLAMA {
        return Vec::new();
    }
    if provider != FREEFLOW {
        return vec![field(provider, "api_key_key").to_string()];
    }
    let backends: Vec<&str> = models.iter().filter_map(|model| freeflow_backend(model)).collect();
    let mut keys = Vec::new();
    if backends.is_empty() || backends.contains(&"gemini") {
        keys.push(catalog::text(&["freeflow", "gemini_api_key_key"]).to_string());
    }
    if backends.contains(&"groq") {
        keys.push(catalog::text(&["freeflow", "groq_api_key_key"]).to_string());
    }
    keys
}

/// The config key that overrides a provider's base URL; empty for one without.
pub fn base_url_key(provider: &str) -> &'static str {
    field(provider, "base_url_key")
}

pub fn provider_icon(provider: &str) -> String {
    let brands = catalog::object(&["provider_brands"]);
    brands.get(&pytext::strip(provider).to_lowercase()).and_then(Value::as_str).unwrap_or_default().to_string()
}

static MODEL_BRANDS: LazyLock<Vec<(Regex, &'static str)>> = LazyLock::new(|| {
    let pairs = catalog::value(&["model_brands"]).as_array().unwrap_or_default();
    pairs
        .iter()
        .filter_map(Value::as_array)
        .map(|pair| (Regex::new(pair[0].as_str().unwrap_or_default()).expect("catalog model_brands pattern"), pair[1].as_str().unwrap_or_default()))
        .collect()
});

/// The brand of a model's maker, read from its id ("cc/claude-opus-5" is Anthropic's).
pub fn model_icon(model: &str) -> String {
    let text = pytext::strip(model).to_lowercase();
    MODEL_BRANDS.iter().find(|(pattern, _)| pattern.is_match(&text)).map(|(_, brand)| brand.to_string()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn aliases_and_unknown_names_normalize_like_python() {
        assert_eq!(normalize(" DS "), "deepseek");
        assert_eq!(normalize("Claude"), "anthropic");
        assert_eq!(normalize("custom:Foo"), "custom:foo");
        assert_eq!(normalize("whatever"), "openai");
        assert_eq!(label("custom:foo"), "Custom: foo");
        assert_eq!(label("custom"), "OpenAI");
    }

    #[test]
    fn model_ids_name_their_maker() {
        assert_eq!(model_icon("o3"), "openai");
        assert_eq!(model_icon("solo3"), "");
        assert_eq!(model_icon("cc/claude-opus-5"), "anthropic");
    }

    #[test]
    fn freeflow_needs_the_key_of_each_backend_its_models_use() {
        assert_eq!(required_secret_keys(FREEFLOW, &[]), ["gemini_api_key"]);
        assert!(required_secret_keys(OLLAMA, &[]).is_empty());
        assert_eq!(required_secret_keys(FREEFLOW, &["openai/gpt-oss-120b".to_string()]), ["groq_api_key"]);
        assert_eq!(required_secret_keys("qwen", &[]), ["qwen_api_key"]);
    }

    #[test]
    fn a_typed_model_is_checked_like_an_omniroute_id() {
        assert_eq!(omniroute_model_error("a//b"), Some("Model id cannot have empty path segments"));
        assert_eq!(omniroute_model_error("a b"), Some("Model id cannot contain whitespace"));
        assert_eq!(omniroute_model_error("auto"), None);
    }
}
