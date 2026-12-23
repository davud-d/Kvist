//! The provider, model, role, reasoning-effort and API-setting tables of
//! `kernel/llm/catalog.json`, built into the program.
//!
//! The Python core loads the same file (`kernel/llm/catalog.py`), so both
//! implementations read one source. The file is part of the build: a shape it
//! must have is a bug in the file, caught by `cargo test` before it ships.

use std::sync::LazyLock;

use crate::json::{self, Object, Value};

static CATALOG: LazyLock<Object> = LazyLock::new(|| match json::parse(include_str!("../../llm/catalog.json")) {
    Some(Value::Object(object)) => object,
    _ => panic!("kernel/llm/catalog.json is not a JSON object"),
});

/// The value at `path`, a key per level.
pub fn value(path: &[&str]) -> &'static Value {
    let mut current = CATALOG.get(path[0]);
    for key in &path[1..] {
        current = current.and_then(Value::as_object).and_then(|object| object.get(key));
    }
    current.unwrap_or_else(|| panic!("kernel/llm/catalog.json has no {}", path.join(".")))
}

pub fn object(path: &[&str]) -> &'static Object {
    value(path).as_object().unwrap_or_else(|| panic!("catalog {} is not an object", path.join(".")))
}

pub fn text(path: &[&str]) -> &'static str {
    value(path).as_str().unwrap_or_else(|| panic!("catalog {} is not a string", path.join(".")))
}

/// A list of strings.
pub fn texts(path: &[&str]) -> Vec<&'static str> {
    let items = value(path).as_array().unwrap_or_else(|| panic!("catalog {} is not a list", path.join(".")));
    items.iter().map(|item| item.as_str().unwrap_or_else(|| panic!("catalog {} holds a non-string", path.join(".")))).collect()
}

/// Entries of an object, notes (keys starting with `_`) left out.
pub fn entries(path: &[&str]) -> impl Iterator<Item = (&'static str, &'static Value)> {
    object(path).iter().filter(|(key, _)| !key.starts_with('_')).map(|(key, value)| (key.as_str(), value))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_table_the_program_reads_has_its_shape() {
        assert!(!texts(&["model_roles"]).is_empty());
        assert!(!texts(&["agent_roles"]).is_empty());
        assert!(texts(&["effort", "levels"]).contains(&text(&["effort", "default"])));
        for (_, entry) in entries(&["manual_providers"]) {
            let entry = entry.as_object().unwrap();
            for key in ["label", "api_key_key", "base_url_key", "default_base_url"] {
                assert!(entry.get(key).and_then(Value::as_str).is_some(), "{key}");
            }
        }
        for (_, models) in entries(&["model_defaults"]) {
            for role in texts(&["model_roles"]) {
                assert!(models.as_object().unwrap().get(role).and_then(Value::as_str).is_some());
            }
        }
        assert!(entries(&["model_names", "words"]).all(|(_, spelling)| spelling.as_str().is_some()));
        assert!(!texts(&["model_names", "dashed"]).is_empty());
        for pair in value(&["model_brands"]).as_array().unwrap() {
            let pair = pair.as_array().unwrap();
            regex::Regex::new(pair[0].as_str().unwrap()).unwrap();
        }
        assert!(value(&["api_settings"]).as_array().is_some_and(|settings| !settings.is_empty()));
    }
}
