//! `~/.kvist/config.json` as `kernel/config/user_config.py` reads and changes it:
//! the same file, the same lock and backup, the same failure texts.

use crate::catalog;
use crate::config::config_path_and_boundary;
use crate::durable;
use crate::error::{OpError, Result};
use crate::json::{Object, Value};
use crate::pytext;

pub const LLM_PROVIDER_KEY: &str = "llm_provider";
pub const LLM_MODELS_KEY: &str = "llm_models";
pub const ROLE_SELECTION_KEY: &str = "role_selection";
pub const REASONING_EFFORT_KEY: &str = "reasoning_effort";
pub const CUSTOM_PROVIDERS_KEY: &str = "custom_providers";
pub const API_SETTINGS_KEY: &str = "api_settings";
/// A host that runs Kvist for someone else (the cloud) sets the level here: it has no config to edit.
const REASONING_EFFORT_ENV: &str = "KVIST_REASONING_EFFORT";
/// The OpenAI key is also read under the name older builds saved it as.
const OPENAI_KEY: &str = "openai_api_key";
const LEGACY_OPENAI_KEY: &str = "OPENAI_API_KEY";

pub fn load() -> Result<Object> {
    let (path, boundary) = config_path_and_boundary()?;
    durable::read_json_object(&path, &boundary, true).map_err(|error| {
        if error.is_corrupt() {
            OpError::Storage("User config is invalid.".to_string())
        } else if error.is_storage() {
            OpError::Storage("Failed to read user config.".to_string())
        } else {
            error
        }
    })
}

fn saving_failed(error: OpError) -> OpError {
    if error.is_corrupt() {
        OpError::Storage("User config is invalid; refusing to overwrite it.".to_string())
    } else if error.is_storage() {
        OpError::Storage("Failed to save user config.".to_string())
    } else {
        error
    }
}

/// Read, change and write the config under its lock, as `_update_user_config` does.
pub fn update(change: impl FnOnce(&mut Object) -> Result<()>) -> Result<()> {
    let (path, boundary) = config_path_and_boundary()?;
    let mut failure = None;
    durable::update_json_object(&path, &boundary, true, true, |mut config| {
        if let Err(error) = change(&mut config) {
            failure = Some(error);
        }
        config
    })
    .map_err(saving_failed)?;
    failure.map_or(Ok(()), Err)
}

/// Replace the whole config (`save_user_config`).
pub fn replace(config: &Object) -> Result<()> {
    let (path, boundary) = config_path_and_boundary()?;
    durable::write_json_object(&path, config, &boundary).map_err(saving_failed)
}

/// `str(value)` for the JSON values a config holds; `None` for a missing key.
pub fn py_str(value: Option<&Value>) -> String {
    match value {
        None | Some(Value::Null) => "None".to_string(),
        Some(Value::Bool(flag)) => if *flag { "True" } else { "False" }.to_string(),
        Some(Value::Number(text)) | Some(Value::String(text)) => text.clone(),
        Some(other) => other.to_compact(),
    }
}

/// A non-empty string value, stripped.
pub fn stripped_text(value: Option<&Value>) -> Option<String> {
    let text = pytext::strip(value?.as_str()?);
    (!text.is_empty()).then(|| text.to_string())
}

fn secret_env_names(key: &str) -> Vec<String> {
    if let Some(names) = catalog::object(&["secret_env"]).get(key) {
        return names.as_array().unwrap_or_default().iter().filter_map(Value::as_str).map(str::to_string).collect();
    }
    let manual = catalog::entries(&["manual_providers"]).filter_map(|(_, entry)| entry.as_object());
    let named = manual.flat_map(|entry| [entry.get("api_key_key"), entry.get("base_url_key")]).flatten().filter_map(Value::as_str);
    named.filter(|name| *name == key).map(str::to_uppercase).take(1).collect()
}

/// A secret (or base URL) from the config, then from the environment (`_resolve_secret`).
pub fn resolve_secret(config: &Object, key: &str) -> Option<String> {
    let candidates: &[&str] = if key == OPENAI_KEY { &[OPENAI_KEY, LEGACY_OPENAI_KEY] } else { &[key] };
    if let Some(found) = candidates.iter().find_map(|candidate| stripped_text(config.get(candidate))) {
        return Some(found);
    }
    secret_env_names(key).iter().find_map(|name| {
        let value = std::env::var(name).unwrap_or_default();
        let value = pytext::strip(&value);
        (!value.is_empty()).then(|| value.to_string())
    })
}

/// The name a person is shown for a secret key.
pub fn secret_label(key: &str) -> String {
    if let Some(label) = catalog::object(&["secret_labels"]).get(key).and_then(Value::as_str) {
        return label.to_string();
    }
    catalog::entries(&["manual_providers"])
        .filter_map(|(_, entry)| entry.as_object())
        .find(|entry| entry.get("api_key_key").and_then(Value::as_str) == Some(key))
        .map(|entry| format!("{} API key", entry.get("label").and_then(Value::as_str).unwrap_or_default()))
        .unwrap_or_else(|| key.to_string())
}

/// `normalize_effort(get_saved_reasoning_effort())`.
pub fn saved_effort(config: &Object) -> String {
    let from_environment = std::env::var(REASONING_EFFORT_ENV).unwrap_or_default();
    let from_environment = pytext::casefold(pytext::strip(&from_environment));
    let saved = if from_environment.is_empty() {
        stripped_text(config.get(REASONING_EFFORT_KEY)).map(|text| pytext::casefold(&text)).unwrap_or_default()
    } else {
        from_environment
    };
    let levels = catalog::texts(&["effort", "levels"]);
    match levels.iter().find(|level| **level == saved) {
        Some(level) => level.to_string(),
        None => catalog::text(&["effort", "default"]).to_string(),
    }
}
