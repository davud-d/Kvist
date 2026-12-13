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

pub fn menu(text: &str, mentions: &[String]) -> Vec<Item> {
    if text.starts_with('@') {
        let query = text.to_lowercase();
        return mentions.iter().filter(|item| item.to_lowercase().starts_with(&query))
            .map(|item| Item { name: item.clone(), command: None }).collect();
    }
    slash::suggest(text).into_iter().map(|cmd| Item { name: format!("/{}", cmd.name), command: Some(cmd) }).collect()
}

pub fn enter(text: &str, mentions: &[String], selected: usize) -> slash::Enter {
    if text.starts_with('@') && let Some(item) = menu(text, mentions).get(selected) {
        return slash::Enter::Fill(format!("{} ", item.name));
    }
    slash::resolve_enter(text, selected)
}
