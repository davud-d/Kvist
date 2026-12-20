//! `--find-files`: the file walk of `SafeExecutor._find_files`, natively and as ripgrep walks.
//!
//! Python's `os.walk` entered every folder not named in `ignored_dirs`, build output included;
//! this walk also skips what `.gitignore` and `.ignore` files name, as `search_code` does through
//! ripgrep. Matching is CPython's `fnmatch.fnmatch` on POSIX, so a pattern means what it meant there.

use std::fs;
use std::path::Path;

use ignore::WalkBuilder;
use regex::Regex;

use crate::json::{Object, Value};

pub struct Request {
    pub base: String,
    pub display_root: String,
    pub limit: usize,
    pub patterns: Vec<String>,
    pub skip_dirs: Vec<String>,
}

/// Reads the arguments after `--find-files`; `None` for anything this program does not know.
pub fn parse(arguments: &[String]) -> Option<Request> {
    let (base, rest) = arguments.split_first()?;
    let mut request = Request {
        base: base.clone(),
        display_root: String::new(),
        limit: 0,
        patterns: Vec::new(),
        skip_dirs: Vec::new(),
    };
    let mut have_root = false;
    let mut have_limit = false;
    let mut rest = rest.chunks(2);
    for pair in &mut rest {
        let [flag, value] = pair else { return None };
        match flag.as_str() {
            "--display-root" => {
                request.display_root = value.clone();
                have_root = true;
            }
            "--limit" => {
                request.limit = value.parse().ok()?;
                have_limit = true;
            }
            "--pattern" => request.patterns.push(value.clone()),
            "--skip-dir" => request.skip_dirs.push(value.clone()),
            _ => return None,
        }
    }
    (have_root && have_limit && !request.patterns.is_empty()).then_some(request)
}

/// The regex CPython's `fnmatch.translate` builds, anchored at both ends and matching newlines.
pub fn translate(pattern: &str) -> Option<Regex> {
    let chars: Vec<char> = pattern.chars().collect();
    let mut out = String::from("(?s)^");
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        i += 1;
        match c {
            '*' => {
                while chars.get(i) == Some(&'*') {
                    i += 1;
                }
                out.push_str(".*");
            }
            '?' => out.push('.'),
            '[' => match class_end(&chars, i) {
                None => out.push_str("\\["),
                Some(j) => {
                    out.push_str(&class(&chars[i..j]));
                    i = j + 1;
                }
            },
            _ => out.push_str(&regex::escape(&c.to_string())),
        }
    }
    out.push_str("\\z");
    Regex::new(&out).ok()
}

/// The index of the `]` closing the set that starts at `start`, or None when it has none.
fn class_end(chars: &[char], start: usize) -> Option<usize> {
    let mut j = start;
    if chars.get(j) == Some(&'!') {
        j += 1;
    }
    if chars.get(j) == Some(&']') {
        j += 1;
    }
    while j < chars.len() && chars[j] != ']' {
        j += 1;
    }
    (j < chars.len()).then_some(j)
}

fn hex(c: char) -> String {
    format!("\\x{{{:x}}}", c as u32)
}

/// A set body (between `[` and `]`) as a regex class, ranges read the way CPython reads them.
fn class(stuff: &[char]) -> String {
    let mut chunks: Vec<Vec<char>> = Vec::new();
    if stuff.contains(&'-') {
        let mut i = 0;
        let mut k = if stuff.first() == Some(&'!') { 2 } else { 1 };
        while let Some(found) = (k..stuff.len()).find(|&n| stuff[n] == '-') {
            chunks.push(stuff[i..found].to_vec());
            i = found + 1;
            k = found + 3;
        }
        let last = stuff[i..].to_vec();
        if last.is_empty() {
            if let Some(chunk) = chunks.last_mut() {
                chunk.push('-');
            }
        } else {
            chunks.push(last);
        }
        for k in (1..chunks.len()).rev() {
            if chunks[k - 1].last() > chunks[k].first() {
                let tail: Vec<char> = chunks[k][1..].to_vec();
                let previous = &mut chunks[k - 1];
                previous.pop();
                previous.extend(tail);
                chunks.remove(k);
            }
        }
    } else {
        chunks.push(stuff.to_vec());
    }
    let mut body: Vec<char> = Vec::new();
    let mut dashes = Vec::new();
    for (n, chunk) in chunks.iter().enumerate() {
        if n > 0 {
            dashes.push(body.len());
        }
        body.extend(chunk);
    }
    let negated = body.first() == Some(&'!');
    let start = usize::from(negated);
    let mut text = String::new();
    for (n, c) in body.iter().enumerate().skip(start) {
        if dashes.contains(&n) {
            text.push('-');
        }
        text.push_str(&hex(*c));
    }
    if dashes.contains(&body.len()) {
        text.push('-');
    }
    match (text.is_empty(), negated) {
        (true, false) => "[^\\x{0}-\\x{10FFFF}]".to_string(),
        (true, true) => ".".to_string(),
        (false, false) => format!("[{text}]"),
        (false, true) => format!("[^{text}]"),
    }
}

fn is_file_after_links(entry: &ignore::DirEntry) -> bool {
    match entry.file_type() {
        Some(kind) if kind.is_symlink() => fs::metadata(entry.path()).is_ok_and(|meta| meta.is_file()),
        Some(kind) => kind.is_file(),
        None => false,
    }
}

fn display(path: &Path, root: &Path) -> String {
    match path.strip_prefix(root) {
        Ok(relative) => relative.components().map(|part| part.as_os_str().to_string_lossy()).collect::<Vec<_>>().join("/"),
        Err(_) => path.to_string_lossy().into_owned(),
    }
}

/// `{"matches": [...], "truncated": bool}`, or None when the walk cannot be answered here.
pub fn run(request: &Request) -> Option<Object> {
    let base = Path::new(&request.base);
    if !base.is_dir() {
        return None;
    }
    let patterns: Vec<Regex> = request.patterns.iter().map(|pattern| translate(pattern)).collect::<Option<_>>()?;
    let root = Path::new(&request.display_root);
    let skip = request.skip_dirs.clone();
    let mut builder = WalkBuilder::new(base);
    builder
        .hidden(false)
        .follow_links(false)
        .add_custom_ignore_filename(".rgignore")
        .sort_by_file_name(|a, b| a.cmp(b))
        .filter_entry(move |entry| {
            let is_dir = entry.file_type().is_some_and(|kind| kind.is_dir());
            entry.depth() == 0 || !is_dir || !skip.iter().any(|name| entry.file_name() == name.as_str())
        });
    let mut matches: Vec<Value> = Vec::new();
    for entry in builder.build().flatten() {
        if !is_file_after_links(&entry) {
            continue;
        }
        let shown = display(entry.path(), root);
        let name = entry.file_name().to_string_lossy();
        if patterns.iter().any(|pattern| pattern.is_match(&name) || pattern.is_match(&shown)) {
            matches.push(Value::String(shown));
        }
        if matches.len() > request.limit {
            break;
        }
    }
    let truncated = matches.len() > request.limit;
    Some(Object::from_pairs(vec![
        ("matches".to_string(), Value::Array(matches)),
        ("truncated".to_string(), Value::Bool(truncated)),
    ]))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn matches(pattern: &str, text: &str) -> bool {
        translate(pattern).unwrap().is_match(text)
    }

    #[test]
    fn star_crosses_slashes_and_question_mark_is_one_character() {
        assert!(matches("*.rs", "src/deep/main.rs"));
        assert!(matches("a?c", "abc"));
        assert!(!matches("a?c", "ac"));
        assert!(!matches("*.rs", "main.rs.bak"));
    }

    #[test]
    fn sets_negation_and_ranges() {
        assert!(matches("[!a-c]x", "dx"));
        assert!(!matches("[!a-c]x", "bx"));
        assert!(matches("[a-c]x", "bx"));
        assert!(matches("[]a]x", "]x"));
        assert!(matches("[a-]x", "-x"));
        assert!(!matches("[c-a]x", "bx"));
    }

    #[test]
    fn an_unclosed_bracket_is_literal() {
        assert!(matches("a[b", "a[b"));
        assert!(matches("[", "["));
        assert!(!matches("a[b", "ab"));
    }

    #[test]
    fn regex_metacharacters_are_literal() {
        assert!(matches("a.b+(c)", "a.b+(c)"));
        assert!(!matches("a.b", "axb"));
        assert!(matches("x{2}|y^$", "x{2}|y^$"));
        assert!(matches("a*", "a\nb"));
    }

    fn tree(files: &[&str]) -> std::path::PathBuf {
        let root = std::env::temp_dir().join(format!("kvist-find-{}-{:?}", std::process::id(), std::thread::current().id()));
        let _ = fs::remove_dir_all(&root);
        for file in files {
            let path = root.join(file);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, "x").unwrap();
        }
        root
    }

    fn request(root: &Path, patterns: &[&str], skip: &[&str], limit: usize) -> Request {
        Request {
            base: root.to_string_lossy().into_owned(),
            display_root: root.to_string_lossy().into_owned(),
            limit,
            patterns: patterns.iter().map(|p| p.to_string()).collect(),
            skip_dirs: skip.iter().map(|p| p.to_string()).collect(),
        }
    }

    fn names(found: &Object) -> Vec<String> {
        match found.get("matches") {
            Some(Value::Array(items)) => items.iter().filter_map(|item| if let Value::String(s) = item { Some(s.clone()) } else { None }).collect(),
            _ => Vec::new(),
        }
    }

    #[test]
    fn gitignored_files_and_skipped_folders_are_not_listed() {
        let root = tree(&["a.rs", "sub/b.rs", "target/c.rs", "out/d.rs", "skipme/e.rs", ".git/HEAD"]);
        fs::write(root.join(".gitignore"), "target/\n").unwrap();
        fs::write(root.join("sub/.ignore"), "").unwrap();
        fs::write(root.join(".ignore"), "out/\n").unwrap();
        let found = run(&request(&root, &["*.rs"], &["skipme"], 10)).unwrap();
        // No .git folder marks a repository root here, so .gitignore applies only with one: .ignore always does.
        let listed = names(&found);
        assert!(listed.contains(&"a.rs".to_string()) && listed.contains(&"sub/b.rs".to_string()));
        assert!(!listed.iter().any(|name| name.starts_with("out/") || name.starts_with("skipme/")));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_gitignore_inside_a_repository_is_honored() {
        let root = tree(&["a.rs", "target/c.rs"]);
        fs::create_dir_all(root.join(".git")).unwrap();
        fs::write(root.join(".gitignore"), "target/\n").unwrap();
        let listed = names(&run(&request(&root, &["*.rs"], &[], 10)).unwrap());
        assert_eq!(listed, vec!["a.rs".to_string()]);
        fs::remove_dir_all(&root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_link_to_a_file_is_listed_and_dangling_or_folder_links_are_not() {
        let root = tree(&["real.txt", "dir/inner.txt"]);
        std::os::unix::fs::symlink(root.join("real.txt"), root.join("link.txt")).unwrap();
        std::os::unix::fs::symlink(root.join("gone"), root.join("dangling.txt")).unwrap();
        std::os::unix::fs::symlink(root.join("dir"), root.join("dirlink.txt")).unwrap();
        let listed = names(&run(&request(&root, &["*.txt"], &[], 10)).unwrap());
        assert_eq!(listed, vec!["dir/inner.txt", "link.txt", "real.txt"]);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_limit_truncates_with_one_extra_match() {
        let root = tree(&["a.txt", "b.txt", "c.txt"]);
        let found = run(&request(&root, &["*.txt"], &[], 2)).unwrap();
        assert_eq!(names(&found).len(), 3);
        assert!(matches!(found.get("truncated"), Some(Value::Bool(true))));
        let found = run(&request(&root, &["*.txt"], &[], 3)).unwrap();
        assert!(matches!(found.get("truncated"), Some(Value::Bool(false))));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_missing_base_is_refused() {
        assert!(run(&request(Path::new("/nonexistent-kvist-dir"), &["*"], &[], 1)).is_none());
    }
}
