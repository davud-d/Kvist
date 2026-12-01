// The squirrel is the Claude-style skin's (frontends/tui/ink/ui/skins/claude-code):
// its pictures (for terminals that draw them) and idle thoughts are read from the
// files Ink's make_mascot_frames.py generated, so every interface draws the same
// animal and a new frame reaches all of them. The text cells are this
// interface's own size, in assets/squirrel.json (mascot/make_squirrel.py). The TypeScript constants are JSON
// with comments and trailing commas; this turns them into one JSON file.

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::Path;

const SKIN: &str = "../ink/ui/skins/claude-code";
const FILES: [&str; 4] = ["mascot-images.ts", "mascot-heist-images.ts", "mascot-winter-images.ts", "idle-thoughts.ts"];

fn main() {
    let mut all = BTreeMap::new();
    for file in FILES {
        let path = Path::new(SKIN).join(file);
        println!("cargo:rerun-if-changed={}", path.display());
        let source = fs::read_to_string(&path)
            .unwrap_or_else(|error| panic!("the squirrel's {} cannot be read ({error})", path.display()));
        all.insert(file.trim_end_matches(".ts").to_string(), constants(&source, file));
    }
    let out = Path::new(&env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("mascot.json");
    fs::write(&out, serde_json::to_string(&all).expect("plain JSON values")).expect("OUT_DIR is writable");
}

/// `export const NAME[: Type] = <value>` of one generated file, by name.
fn constants(source: &str, file: &str) -> BTreeMap<String, serde_json::Value> {
    let code: String = source
        .lines()
        .filter(|line| !line.trim_start().starts_with("//") && !line.starts_with("export type"))
        .collect::<Vec<_>>()
        .join("\n");
    let mut found = BTreeMap::new();
    for chunk in code.split("export const ").skip(1) {
        let name: String = chunk.chars().take_while(|c| c.is_alphanumeric() || *c == '_').collect();
        let value = chunk.split_once(" = ").map(|(_, value)| value).unwrap_or_default();
        let json = without_trailing_commas(value.trim().trim_end_matches(';'));
        // Plain constants (a number of milliseconds) parse too and are simply kept.
        if let Ok(parsed) = serde_json::from_str(&json) {
            found.insert(name, parsed);
        }
    }
    assert!(!found.is_empty(), "{file} holds no constants");
    found
}

/// The generator writes `[a, b, ]`; JSON wants `[a, b]`. Strings in these files
/// are base64 pictures or thoughts without `]`, so a comma before a closing
/// bracket is never inside one.
fn without_trailing_commas(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut pending_comma = false;
    let mut in_string = false;
    let mut escaped = false;
    for c in text.chars() {
        if in_string {
            out.push(c);
            escaped = !escaped && c == '\\';
            in_string = escaped || c != '"';
            continue;
        }
        if pending_comma && !c.is_whitespace() {
            if c != ']' {
                out.push(',');
            }
            pending_comma = false;
        }
        match c {
            ',' => pending_comma = true,
            '"' => {
                in_string = true;
                out.push(c);
            }
            c if c.is_whitespace() && pending_comma => {}
            c => out.push(c),
        }
    }
    out
}
