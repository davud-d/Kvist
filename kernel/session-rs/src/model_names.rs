//! Model ids as people read them: `kernel/llm/model_names.py` over the shared catalog.
//!
//! `test_config_native.py` holds the two together.

use std::collections::HashMap;
use std::sync::LazyLock;

use regex::Regex;

use crate::catalog;
use crate::json::Value;
use crate::pytext;

fn pattern(source: &str) -> Regex {
    Regex::new(source).expect("a pattern of this file")
}

static WORDS: LazyLock<HashMap<&'static str, &'static str>> =
    LazyLock::new(|| catalog::entries(&["model_names", "words"]).filter_map(|(word, spelling)| Some((word, spelling.as_str()?))).collect());
static DASHED: LazyLock<Vec<&'static str>> = LazyLock::new(|| catalog::texts(&["model_names", "dashed"]));
static DATED: LazyLock<Vec<&'static str>> = LazyLock::new(|| catalog::texts(&["model_names", "dated"]));
static CURATED: LazyLock<HashMap<&'static str, &'static str>> = LazyLock::new(|| {
    let served = catalog::entries(&["model_names", "served"]);
    let mut names: HashMap<_, _> = served.filter_map(|(id, name)| Some((id, name.as_str()?))).collect();
    for (_, options) in catalog::entries(&["model_options"]) {
        for option in options.as_array().unwrap_or_default().iter().filter_map(Value::as_object) {
            let text = |key: &str| option.get(key).and_then(Value::as_str);
            if let (Some(id), Some(label)) = (text("value"), text("label")) {
                names.entry(id).or_insert(label.split(" (").next().unwrap_or(label));
            }
        }
    }
    names
});
static TAIL: LazyLock<Regex> = LazyLock::new(|| {
    pattern(r"(?i)(?:[-_:@](?:latest|v[0-9]+:[0-9]+|[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}-[0-9]{4}|[0-9]{4}))+$")
});
static MONTH_DAY: LazyLock<Regex> = LazyLock::new(|| pattern(r"[-_:@]([0-9]{4})$"));
static POINT: LazyLock<Regex> = LazyLock::new(|| pattern(r"^(v[0-9]+)p([0-9]+)$"));
static VENDOR: LazyLock<Regex> = LazyLock::new(|| pattern(r"^(?:[A-Za-z]+\.)+([A-Za-z])"));
static SEPARATORS: LazyLock<Regex> = LazyLock::new(|| pattern(r"[-_:@\s\[\]]+"));
static SHORT_NUMBER: LazyLock<Regex> = LazyLock::new(|| pattern(r"^[0-9]{1,2}$"));
static VERSION: LazyLock<Regex> = LazyLock::new(|| pattern(r"^v?[0-9]{1,2}(?:\.[0-9]{1,2})*$"));
static GLUED: LazyLock<Regex> = LazyLock::new(|| pattern(r"^([a-z]{2,})([0-9][0-9.]*)$"));
static UPPER: LazyLock<Regex> = LazyLock::new(|| pattern(r"^[0-9]+(?:\.[0-9]+)?[bkme]$|^[a-z][0-9]"));
static OPENAI_O: LazyLock<Regex> = LazyLock::new(|| pattern(r"^o[0-9]"));

fn capitalized(text: &str) -> String {
    let mut chars = text.chars();
    chars.next().map(|first| first.to_uppercase().chain(chars).collect()).unwrap_or_default()
}

fn word(token: &str) -> String {
    let lower = token.to_lowercase();
    if let Some(spelling) = WORDS.get(lower.as_str()) {
        return spelling.to_string();
    }
    let lower = POINT.replace(&lower, "$1.$2").to_string();
    if let Some(glued) = GLUED.captures(&lower) {
        let name = WORDS.get(&glued[1]).map(|spelling| spelling.to_string()).unwrap_or_else(|| capitalized(&glued[1]));
        return name + &glued[2];
    }
    if OPENAI_O.is_match(&lower) {
        return lower;
    }
    if UPPER.is_match(&lower) {
        return lower.to_uppercase();
    }
    capitalized(token)
}

/// `opus 5 5` is version 5.5; longer numbers are dates and counts, not versions.
fn joined_versions<'a>(tokens: impl Iterator<Item = &'a str>) -> Vec<String> {
    let mut joined: Vec<String> = Vec::new();
    for token in tokens {
        match joined.last_mut() {
            Some(last) if SHORT_NUMBER.is_match(token) && VERSION.is_match(last) => {
                last.push('.');
                last.push_str(token);
            }
            _ => joined.push(token.to_string()),
        }
    }
    joined
}

/// The name of a model to show; an id the rules cannot read is returned as it is.
pub fn model_name(id: &str) -> String {
    let text = pytext::strip(id);
    if let Some(name) = CURATED.get(text) {
        return name.to_string();
    }
    let last = text.rsplit('/').next().unwrap_or(text);
    let unprefixed = VENDOR.replace(last, "$1");
    let bare = TAIL.replace(&unprefixed, "");
    let mut tokens = joined_versions(SEPARATORS.split(&bare).filter(|token| !token.is_empty()));
    if tokens.is_empty() {
        return text.to_string();
    }
    let lower = unprefixed.to_lowercase();
    if let Some(release) = MONTH_DAY.captures(&unprefixed).filter(|_| DATED.iter().any(|vendor| lower.contains(vendor))) {
        tokens.push(release[1].to_string());
    }
    let mut name = word(&tokens[0]);
    for pair in tokens.windows(2) {
        let (previous, token) = (pair[0].to_lowercase(), &pair[1]);
        let dashed = DASHED.contains(&previous.as_str())
            && (token.starts_with(|c: char| c.is_ascii_digit()) || token.eq_ignore_ascii_case("oss"));
        name.push(if dashed { '-' } else { ' ' });
        name.push_str(&word(token));
    }
    name
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ids_read_as_the_names_their_vendors_use() {
        assert_eq!(model_name("kr/claude-opus-5-5"), "Claude Opus 5.5");
        assert_eq!(model_name("gpt-6.2-sol"), "GPT-6.2 Sol");
        assert_eq!(model_name("deepseek-v4.1-flash-1017"), "DeepSeek V4.1 Flash 1017");
        assert_eq!(model_name("deepseek-v4.1-flash"), "DeepSeek V4.1 Flash 1214");
        assert_eq!(model_name("kimi-for-coding"), "Kimi K2.8 Preview");
        assert_eq!(model_name("vendor/"), "vendor/");
        assert_eq!(model_name(""), "");
    }
}
