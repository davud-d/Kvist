use crate::slash;
use serde_json::Value;

pub struct Item {
    pub name: String,
    command: Option<&'static slash::Command>,
}

impl Item {
    pub fn hint(&self, russian: bool) -> &'static str {
        self.command.map_or("", |cmd| cmd.hint(russian))
    }
}

pub fn read(event: &Value) -> Vec<String> {
    event["mentions"].as_array().into_iter().flatten().filter_map(Value::as_str)
        .filter(|s| s.starts_with('@')).map(String::from).collect()
}

/// The folder being browsed after `@file:`, as the core listed it.
#[derive(Default)]
pub struct Paths {
    enabled: bool,
    asked: Option<String>,
    items: Vec<String>,
}

/// What follows `@file:`, split into the folder and the name being typed.
fn typed(text: &str) -> Option<(&str, &str)> {
    let rest = text.strip_prefix("@file:")?.trim_matches('"');
    Some(rest.split_at(rest.rfind('/').map_or(0, |at| at + 1)))
}

fn is_folder(item: &str) -> bool {
    item.starts_with("@file:") && item.trim_end_matches('"').ends_with('/')
}

/// A folder stays open for its contents; picking it again, or a file, ends the mention.
pub fn filled(text: &str, name: &str) -> String {
    if is_folder(name) && name != text { name.to_string() } else { format!("{name} ") }
}

impl Paths {
    pub fn manifest(&mut self, event: &Value) {
        self.enabled = event["path_mentions"].as_bool().unwrap_or(false);
        self.asked = None;
    }

    /// The request to send when the input reached a folder not listed yet.
    pub fn wanted(&mut self, text: &str) -> Option<Value> {
        let folder = typed(text).filter(|_| self.enabled).map(|(folder, _)| folder);
        if folder == self.asked.as_deref() {
            return None;
        }
        self.asked = folder.map(String::from);
        self.items.clear();
        self.asked.as_ref().map(|folder| serde_json::json!({"type": "paths", "query": folder}))
    }

    pub fn answer(&mut self, event: &Value) {
        if event["query"].as_str() == self.asked.as_deref() {
            self.items = event["items"].as_array().into_iter().flatten().filter_map(Value::as_str).map(String::from).collect();
        }
    }

    fn matching(&self, folder: &str, partial: &str) -> Vec<Item> {
        if self.asked.as_deref() != Some(folder) {
            return Vec::new();
        }
        let partial = partial.to_lowercase();
        self.items.iter().filter(|item| {
            typed(item).is_some_and(|_| {
                let path = item["@file:".len()..].trim_matches('"');
                let name = path.get(folder.len()..).unwrap_or("");
                name.to_lowercase().starts_with(&partial) && (!name.starts_with('.') || partial.starts_with('.'))
            })
        }).map(|item| Item { name: item.clone(), command: None }).collect()
    }
}

pub fn menu(text: &str, mentions: &[String], paths: &Paths) -> Vec<Item> {
    if paths.enabled && let Some((folder, partial)) = typed(text) {
        return paths.matching(folder, partial);
    }
    if text.starts_with('@') {
        let query = text.to_lowercase();
        return mentions.iter().filter(|item| item.to_lowercase().starts_with(&query))
            .map(|item| Item { name: item.clone(), command: None }).collect();
    }
    slash::suggest(text).into_iter().map(|cmd| Item { name: format!("/{}", cmd.name), command: Some(cmd) }).collect()
}

pub fn enter(text: &str, mentions: &[String], paths: &Paths, selected: usize) -> slash::Enter {
    if text.starts_with('@') && let Some(item) = menu(text, mentions, paths).get(selected) {
        return slash::Enter::Fill(filled(text, &item.name));
    }
    slash::resolve_enter(text, selected)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_after_file_is_browsed_folder_by_folder() {
        let mut paths = Paths::default();
        paths.manifest(&serde_json::json!({"path_mentions": true}));
        assert_eq!(paths.wanted("@file:../.").unwrap()["query"], "../");
        assert!(paths.wanted("@file:../.c").is_none(), "the same folder is asked for once");
        paths.answer(&serde_json::json!({"query": "../", "items": ["@file:../", "@file:../.config/", "@file:../notes.txt"]}));
        let names = |text: &str| menu(text, &[], &paths).into_iter().map(|item| item.name).collect::<Vec<_>>();
        assert_eq!(names("@file:../"), ["@file:../", "@file:../notes.txt"]);
        assert_eq!(names("@file:../.c"), ["@file:../.config/"]);
        assert_eq!(filled("@file:../.c", "@file:../.config/"), "@file:../.config/");
        assert_eq!(filled("@file:../", "@file:../"), "@file:../ ");
        assert_eq!(filled("@file:../n", "@file:../notes.txt"), "@file:../notes.txt ");
    }
}
