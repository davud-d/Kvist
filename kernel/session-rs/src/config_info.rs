//! `build_config_info` (`kernel/config/config_info.py`): what the next run would use,
//! for every provider, without a model call or a network round trip.

use std::collections::BTreeMap;

use crate::error::{OpError, Result};
use crate::json::{Object, Value};
use crate::model_names::model_name;
use crate::providers::{self, CHATGPT, CLAUDE_AGENT, CUSTOM_PREFIX, OLLAMA};
use crate::user_config::{self, py_str, stripped_text};

/// The scope a ChatGPT sign-in must carry (`chatgpt_endpoints.PLAN_SCOPE`;
/// `test_config_native.py` holds the two equal).
pub const CHATGPT_PLAN_SCOPE: &str = "chatgpt.tokens.use.direct";
const CHATGPT_STORE_KEY: &str = "chatgpt_oauth";

fn pairs(entries: Vec<(&str, Value)>) -> Object {
    Object::from_pairs(entries.into_iter().map(|(key, value)| (key.to_string(), value)).collect())
}

fn texts(items: Vec<String>) -> Value {
    Value::Array(items.into_iter().map(Value::from).collect())
}

/// `chatgpt_auth.has_credentials`: the active account is signed in with the plan scope.
fn chatgpt_signed_in(config: &Object) -> Result<bool> {
    let invalid = || OpError::Storage("ChatGPT credential storage is invalid / Хранилище ChatGPT повреждено.".to_string());
    let store = match config.get(CHATGPT_STORE_KEY) {
        None => return Ok(false),
        Some(Value::Object(store)) => store,
        Some(_) => return Err(invalid()),
    };
    let accounts = match store.get("accounts") {
        None => return Ok(false),
        Some(Value::Object(accounts)) => accounts,
        Some(_) => return Err(invalid()),
    };
    let Some(Value::String(active)) = store.get("active") else {
        return Ok(false);
    };
    let Some(Value::Object(account)) = accounts.get(active) else {
        return Ok(false);
    };
    let truthy = |key: &str| account.get(key).is_some_and(Value::is_truthy);
    // `PLAN_SCOPE in value.get("scopes", [])`, whatever the stored container is.
    let scoped = match account.get("scopes") {
        Some(Value::Array(scopes)) => scopes.iter().any(|scope| scope.as_str() == Some(CHATGPT_PLAN_SCOPE)),
        Some(Value::String(scopes)) => scopes.contains(CHATGPT_PLAN_SCOPE),
        Some(Value::Object(scopes)) => scopes.get(CHATGPT_PLAN_SCOPE).is_some(),
        _ => false,
    };
    Ok(truthy("access_token") && (truthy("refresh_token") || truthy("lent")) && scoped)
}

/// Brand of every model id a provider mentions: its defaults, saved overrides and options.
fn model_icons<'a>(models: impl Iterator<Item = &'a Value>) -> Object {
    let mut icons = Object::new();
    for model in models {
        let model = crate::pytext::strip(model.as_str().unwrap_or_default());
        let icon = providers::model_icon(model);
        if !model.is_empty() && !icon.is_empty() {
            icons.set(model, Value::from(icon));
        }
    }
    icons
}

/// `_model_names`: the readable name of every model id a provider mentions.
fn model_names<'a>(provider: &str, models: impl Iterator<Item = &'a Value>) -> Object {
    let mut names = Object::new();
    for model in models {
        let model = crate::pytext::strip(model.as_str().unwrap_or_default());
        if !model.is_empty() {
            names.set(model, Value::from(model_name(model, provider)));
        }
    }
    names
}

/// `_normalize_provider_models`: the model per role, only the ones set.
pub fn clean_models(models: Option<&Value>) -> Object {
    let models = models.and_then(Value::as_object);
    let mut clean = Object::new();
    for role in ["fast", "smart"] {
        if let Some(model) = stripped_text(models.and_then(|models| models.get(role))) {
            clean.set(role, Value::from(model));
        }
    }
    clean
}

/// `get_saved_models`: the provider's saved model per role.
pub fn saved_models(config: &Object, provider: &str) -> Object {
    clean_models(config.get(user_config::LLM_MODELS_KEY).and_then(Value::as_object).and_then(|all| all.get(provider)))
}

/// `str(info.get(key, default)).strip()`.
fn text_field(info: &Object, key: &str, default: &str) -> Value {
    let text = match info.get(key) {
        None => default.to_string(),
        value => py_str(value),
    };
    Value::from(crate::pytext::strip(&text).to_string())
}

fn by_role(models: &Object) -> Object {
    let roles = providers::model_roles();
    pairs(roles.iter().map(|role| (*role, Value::from(models.get(role).and_then(Value::as_str).unwrap_or_default()))).collect())
}

fn builtin_summary(config: &Object, provider: &'static str) -> Result<Object> {
    let saved = saved_models(config, provider);
    let (resolved, _warnings) = providers::resolve_models(provider, &saved);
    let roles = providers::model_roles();
    let manual = roles.iter().any(|role| resolved.get(role).and_then(Value::as_str).is_none_or(str::is_empty));
    let models: Vec<String> = resolved.iter().filter_map(|(_, model)| model.as_str().map(str::to_string)).collect();
    let required = providers::required_secret_keys(provider, &models);
    let mut missing: Vec<String> =
        required.iter().filter(|key| user_config::resolve_secret(config, key).is_none()).map(|key| user_config::secret_label(key)).collect();
    if provider == CHATGPT {
        missing = if chatgpt_signed_in(config)? { Vec::new() } else { vec!["Continue with ChatGPT / Войти через ChatGPT".to_string()] };
    }
    if provider == CLAUDE_AGENT && config.get("claude_agent_connected").and_then(Value::as_str) != Some("yes") {
        missing.push("Continue with Claude / Войти через Claude".to_string());
    }
    let defaults = by_role(&resolved);
    let saved = by_role(&saved);
    let options: Vec<Value> = providers::model_options(provider)
        .into_iter()
        .map(|option| {
            let mut option = option.as_object().cloned().unwrap_or_default();
            let icon = providers::model_icon(option.get("value").and_then(Value::as_str).unwrap_or_default());
            option.set("icon", Value::from(icon));
            Value::Object(option)
        })
        .collect();
    let option_values = options.iter().filter_map(|option| option.as_object()?.get("value"));
    let mentioned = || defaults.iter().map(|(_, model)| model).chain(saved.iter().map(|(_, model)| model)).chain(option_values.clone());
    let icons = model_icons(mentioned());
    let names = model_names(provider, mentioned());
    Ok(pairs(vec![
        ("auth_type", Value::from(match provider {
            CHATGPT | CLAUDE_AGENT => "oauth",
            OLLAMA => "none",
            _ => "api_key",
        })),
        ("id", Value::from(provider)),
        ("label", Value::from(providers::label(provider))),
        ("icon", Value::from(providers::provider_icon(provider))),
        ("custom", Value::Bool(false)),
        ("requires_manual_models", Value::Bool(manual)),
        ("defaults", Value::Object(defaults)),
        ("saved_models", Value::Object(saved)),
        ("options", Value::Array(options)),
        ("model_icons", Value::Object(icons)),
        ("model_names", Value::Object(names)),
        ("has_credentials", Value::Bool(missing.is_empty())),
        ("missing_keys", texts(missing)),
    ]))
}

/// `get_custom_providers`: the valid custom provider entries, by name.
pub fn custom_providers(config: &Object) -> BTreeMap<String, Object> {
    let mut found = BTreeMap::new();
    let Some(all) = config.get(user_config::CUSTOM_PROVIDERS_KEY).and_then(Value::as_object) else {
        return found;
    };
    for (name, info) in all.iter() {
        let Some(info) = info.as_object() else { continue };
        let Some(base_url) = stripped_text(info.get("base_url")) else { continue };
        let mut entry = pairs(vec![
            ("label", text_field(info, "label", name)),
            ("protocol", text_field(info, "protocol", "openai")),
            ("base_url", Value::from(base_url)),
            ("api_key", text_field(info, "api_key", "")),
            ("models", Value::Object(clean_models(info.get("models")))),
            ("streaming", Value::Bool(info.get("streaming").is_some_and(Value::is_truthy))),
        ]);
        let headers = clean_headers(info.get("headers"));
        if !headers.is_empty() {
            entry.set("headers", Value::Object(headers));
        }
        found.insert(name.clone(), entry);
    }
    found
}

/// `_normalize_provider_headers`: non-empty string pairs, stripped.
pub fn clean_headers(headers: Option<&Value>) -> Object {
    let mut clean = Object::new();
    for (name, value) in headers.and_then(Value::as_object).map(|headers| headers.iter().collect::<Vec<_>>()).unwrap_or_default() {
        let (name, Some(value)) = (crate::pytext::strip(name), value.as_str().map(crate::pytext::strip)) else { continue };
        if !name.is_empty() && !value.is_empty() {
            clean.set(name, Value::from(value));
        }
    }
    clean
}

fn custom_summary(name: &str, info: &Object) -> Object {
    let provider = format!("{CUSTOM_PREFIX}{name}");
    let models = info.get("models").and_then(Value::as_object).cloned().unwrap_or_default();
    let saved = by_role(&models);
    let has_key = stripped_text(info.get("api_key")).is_some();
    let icons = model_icons(saved.iter().map(|(_, model)| model));
    let names = model_names(&provider, saved.iter().map(|(_, model)| model));
    pairs(vec![
        ("id", Value::from(provider.clone())),
        ("label", Value::from(providers::label(&provider))),
        ("icon", Value::from("")),
        ("custom", Value::Bool(true)),
        ("requires_manual_models", Value::Bool(true)),
        ("defaults", Value::Object(saved.clone())),
        ("saved_models", Value::Object(saved)),
        ("options", Value::Array(Vec::new())),
        ("model_icons", Value::Object(icons)),
        ("model_names", Value::Object(names)),
        ("base_url", info.get("base_url").cloned().unwrap_or(Value::from(""))),
        ("has_credentials", Value::Bool(has_key)),
        ("missing_keys", texts(if has_key { Vec::new() } else { vec!["API key".to_string()] })),
    ])
}

pub fn build() -> Result<Object> {
    let config = user_config::load()?;
    let builtin = providers::listed().into_iter().map(|provider| builtin_summary(&config, provider).map(Value::Object)).collect::<Result<Vec<_>>>()?;
    let custom = custom_providers(&config).iter().map(|(name, info)| Value::Object(custom_summary(name, info))).collect();
    let saved_provider = providers::normalize(&match config.get(user_config::LLM_PROVIDER_KEY) {
        None => providers::OPENAI.to_string(),
        value => py_str(value),
    });
    let saved_role = stripped_text(config.get(user_config::ROLE_SELECTION_KEY)).unwrap_or_else(|| "auto".to_string());
    Ok(pairs(vec![
        ("ok", Value::Bool(true)),
        ("saved_provider", Value::from(saved_provider)),
        ("saved_role", Value::from(saved_role)),
        ("saved_effort", Value::from(user_config::saved_effort(&config))),
        ("providers", Value::Array(builtin)),
        ("custom_providers", Value::Array(custom)),
    ]))
}
