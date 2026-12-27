//! The YAML header of a skill file, read as leniently as the agents themselves read it.
//!
//! Real headers are often not valid YAML ("description: Use when: ..." has an unquoted colon), and a
//! strict parser would refuse skills that work everywhere else. Only what a skill header uses is
//! understood: scalars (plain, quoted, folded, literal), lists, and one level of nested keys, which
//! come out as `metadata.version`.

pub struct Document {
    fields: Vec<(String, String)>,
    pub body: String,
}

impl Document {
    pub fn get(&self, key: &str) -> &str {
        self.fields.iter().find(|(name, _)| name == key).map_or("", |(_, value)| value.as_str())
    }

    pub fn is_true(&self, key: &str) -> bool {
        self.get(key).split_whitespace().next().is_some_and(|word| word.eq_ignore_ascii_case("true"))
    }

    pub fn is_false(&self, key: &str) -> bool {
        self.get(key).split_whitespace().next().is_some_and(|word| word.eq_ignore_ascii_case("false"))
    }
}

pub fn parse(text: &str) -> Document {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text).replace("\r\n", "\n");
    let lines: Vec<&str> = text.split('\n').collect();
    let end = lines.iter().skip(1).position(|line| matches!(line.trim_end(), "---" | "..."));
    let (Some("---"), Some(end)) = (lines.first().map(|line| line.trim_end()), end) else {
        return Document { fields: Vec::new(), body: text };
    };
    Document { fields: fields(&lines[1..=end]), body: lines[end + 2..].join("\n").trim_start_matches('\n').to_string() }
}

fn fields(lines: &[&str]) -> Vec<(String, String)> {
    let mut found = Vec::new();
    let mut at = 0;
    while at < lines.len() {
        let line = lines[at];
        at += 1;
        if indent(line) > 0 || line.trim_start().starts_with('#') {
            continue;
        }
        let Some((key, value)) = key_and_value(line) else { continue };
        let first = at;
        while at < lines.len() && (lines[at].trim().is_empty() || indent(lines[at]) > 0 || lines[at].starts_with("- ")) {
            at += 1;
        }
        let block = &lines[first..at];
        if value.is_empty() {
            nested(key, block, &mut found);
        } else {
            found.push((key.to_string(), scalar(value, block)));
        }
    }
    found
}

fn indent(line: &str) -> usize {
    line.len() - line.trim_start_matches([' ', '\t']).len()
}

/// `key: value`; a line whose text before the colon is not a plain word is no key.
fn key_and_value(line: &str) -> Option<(&str, &str)> {
    let (key, value) = line.split_once(':')?;
    let key = key.trim().trim_matches(['"', '\'']);
    let plain = !key.is_empty() && key.chars().all(|c| c.is_alphanumeric() || "-_/.".contains(c));
    (plain && (value.is_empty() || value.starts_with([' ', '\t']))).then(|| (key, value.trim()))
}

/// What stands under a key with no value of its own: a list, nested keys, or a text on the next lines.
fn nested(key: &str, block: &[&str], found: &mut Vec<(String, String)>) {
    let lines: Vec<&str> = block.iter().map(|line| line.trim()).filter(|line| !line.is_empty()).collect();
    if lines.iter().any(|line| line.starts_with("- ")) {
        let items: Vec<String> = lines.iter().filter_map(|line| line.strip_prefix("- ")).map(|item| unquote(item.trim())).collect();
        found.push((key.to_string(), items.join(", ")));
        return;
    }
    if lines.first().is_some_and(|line| key_and_value(line).is_none()) {
        found.push((key.to_string(), unquote(&lines.join(" "))));
        return;
    }
    let depth = block.iter().filter(|line| !line.trim().is_empty()).map(|line| indent(line)).min().unwrap_or(0);
    let inner: Vec<&str> = block.iter().map(|line| line.get(depth..).unwrap_or("")).collect();
    for (name, value) in fields(&inner) {
        found.push((format!("{key}.{name}"), value));
    }
}

fn scalar(value: &str, block: &[&str]) -> String {
    let rest = block.iter().map(|line| line.trim());
    // "|", ">", and their variants ("|-", ">+", "|2"): the text is the lines below.
    if value.starts_with(['|', '>']) && value[1..].chars().all(|c| c.is_ascii_digit() || c == '-' || c == '+') {
        return rest.collect::<Vec<_>>().join("\n").trim().to_string();
    }
    let whole = std::iter::once(value).chain(rest).filter(|line| !line.is_empty()).collect::<Vec<_>>().join(" ");
    unquote(&whole)
}

fn unquote(text: &str) -> String {
    if text.len() >= 2 && text.starts_with('"') && text.ends_with('"') {
        let mut plain = String::with_capacity(text.len());
        let mut characters = text[1..text.len() - 1].chars();
        while let Some(character) = characters.next() {
            match (character, character == '\\') {
                (_, true) => match characters.next() {
                    Some('n') => plain.push('\n'),
                    Some('t') => plain.push('\t'),
                    Some(other) => plain.push(other),
                    None => plain.push('\\'),
                },
                (other, false) => plain.push(other),
            }
        }
        return plain;
    }
    if text.len() >= 2 && text.starts_with('\'') && text.ends_with('\'') {
        return text[1..text.len() - 1].replace("''", "'");
    }
    text.to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_unquoted_colon_does_not_break_the_header() {
        let read = parse("---\nname: hf-cli\ndescription: Hub CLI. Use when: a model is named\n---\n\n# Title\n");
        assert_eq!(read.get("name"), "hf-cli");
        assert_eq!(read.get("description"), "Hub CLI. Use when: a model is named");
        assert_eq!(read.body, "# Title\n");
    }

    #[test]
    fn folded_quoted_nested_and_listed_values_are_read() {
        let read = parse(
            "---\ndescription: >-\n  One\n  two.\nshort: \"a \\\"b\\\"\"\nsingle: 'it''s'\nmetadata:\n  version: 1.2.3\n  opencode/autoinvoke: false\nallowed-tools:\n  - Read\n  - Bash(git *)\nflag: true\n---\nbody",
        );
        assert_eq!(read.get("description"), "One\ntwo.");
        assert_eq!(read.get("short"), "a \"b\"");
        assert_eq!(read.get("single"), "it's");
        assert_eq!(read.get("metadata.version"), "1.2.3");
        assert!(read.is_false("metadata.opencode/autoinvoke"));
        assert_eq!(read.get("allowed-tools"), "Read, Bash(git *)");
        assert!(read.is_true("flag"));
        assert_eq!(read.body, "body");
    }

    #[test]
    fn a_file_without_a_closed_header_is_all_body() {
        assert_eq!(parse("---\nname: x\nno end").body, "---\nname: x\nno end");
        assert_eq!(parse("# Just text").body, "# Just text");
        assert_eq!(parse("---\n---\nbody").body, "body");
    }
}
