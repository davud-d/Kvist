//! JSON with comments and trailing commas, as OpenCode's `opencode.jsonc` allows.

use crate::json::{self, Value};

pub fn parse(text: &str) -> Option<Value> {
    json::parse(text).or_else(|| json::parse(&without_trailing_commas(&without_comments(text))))
}

fn without_comments(text: &str) -> String {
    let mut plain = String::with_capacity(text.len());
    let mut characters = text.chars().peekable();
    let mut quoted = false;
    while let Some(character) = characters.next() {
        if quoted {
            plain.push(character);
            match character {
                '\\' => plain.extend(characters.next()),
                '"' => quoted = false,
                _ => {}
            }
            continue;
        }
        match (character, characters.peek()) {
            ('/', Some('/')) => {
                while characters.next_if(|next| *next != '\n').is_some() {}
            }
            ('/', Some('*')) => {
                characters.next();
                let mut before = ' ';
                for next in characters.by_ref() {
                    if before == '*' && next == '/' {
                        break;
                    }
                    before = next;
                }
                plain.push(' ');
            }
            _ => {
                quoted = character == '"';
                plain.push(character);
            }
        }
    }
    plain
}

fn without_trailing_commas(text: &str) -> String {
    let mut plain = String::with_capacity(text.len());
    let mut characters = text.char_indices();
    let mut quoted = false;
    while let Some((at, character)) = characters.next() {
        if quoted && character == '\\' {
            plain.push(character);
            plain.extend(characters.next().map(|(_, escaped)| escaped));
            continue;
        }
        if character == '"' {
            quoted = !quoted;
        }
        let closes = || text[at + 1..].trim_start().starts_with(['}', ']']);
        if character == ',' && !quoted && closes() {
            continue;
        }
        plain.push(character);
    }
    plain
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn comments_and_trailing_commas_go_and_strings_stay() {
        let read = parse("{ // note\n \"url\": \"https://x/*y*/,}\", /* a */ \"list\": [1, 2,],\n}").unwrap();
        let object = read.as_object().unwrap();
        assert_eq!(object.get("url").unwrap().as_str(), Some("https://x/*y*/,}"));
        assert_eq!(object.get("list").unwrap().as_array().unwrap().len(), 2);
        assert!(parse("{ broken").is_none());
    }
}
