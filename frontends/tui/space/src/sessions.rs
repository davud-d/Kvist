// The model behind the list of sessions (sessions_view.rs): what the hub said about
// each one, the order they stand in and the one that is selected. The order answers
// what the person wants to know first: pinned ones, then who waits for them, then who
// is at work, then everything else by project. Nothing here draws or talks to anybody.

use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum State {
    NeedsYou,
    Working,
    Ready,
    Inactive,
}

impl State {
    fn of(name: &str) -> State {
        match name {
            "needs_you" => State::NeedsYou,
            "working" => State::Working,
            "ready" => State::Ready,
            _ => State::Inactive,
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub struct Key {
    pub workspace: String,
    pub session: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub key: Key,
    pub title: String,
    pub state: State,
    /// What it does now (`doing` of the hub's row), `Null` when nothing.
    pub doing: Value,
    /// The question it waits with.
    pub question: String,
    pub model: String,
    pub effort: String,
    pub updated: f64,
    pub unseen: bool,
    pub pinned: bool,
    /// It works in its own copy of the project.
    pub worktree: bool,
}

impl Row {
    /// `None` for what is no session to the person yet: a folder still being asked about,
    /// or a new session nothing was said in.
    fn of(row: &Value) -> Option<Row> {
        let text = |key: &str| row.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        let flag = |key: &str| row.get(key).and_then(Value::as_bool);
        let key = Key { workspace: text("workspace"), session: text("session") };
        if key.session.is_empty() || key.session.starts_with('?') || flag("used") == Some(false) {
            return None;
        }
        Some(Row {
            key,
            title: text("title"),
            state: State::of(&text("state")),
            doing: row.get("doing").cloned().unwrap_or(Value::Null),
            question: text("question"),
            model: text("model"),
            effort: text("effort"),
            updated: row.get("updated_at").and_then(Value::as_f64).unwrap_or(0.0),
            unseen: flag("unseen") == Some(true),
            pinned: flag("pinned") == Some(true),
            worktree: flag("worktree") == Some(true),
        })
    }
}

/// The group a session stands in; the order of the variants is the order on screen.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Section {
    Pinned,
    Waiting,
    Working,
    /// The folder of what neither waits nor works.
    Project(String),
}

/// One thing in the list, from top to bottom.
#[derive(Debug, PartialEq)]
pub enum Entry<'a> {
    Heading(Section),
    Session(&'a Row),
    /// Older sessions are on the disk; choosing it asks for them.
    More,
}

/// What the selection stands on: a session, wherever the list moves it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Selected {
    Session(Key),
    More,
}

#[derive(Default)]
pub struct List {
    rows: Vec<Row>,
    more: bool,
    pub selected: Option<Selected>,
    /// The window's folder (its project comes first) and session.
    pub here: Key,
}

impl List {
    pub fn new(here: Key) -> List {
        List { here, ..List::default() }
    }

    /// Takes the hub's list and returns the sessions that got a core since the last one.
    pub fn update(&mut self, event: &Value) -> Vec<Key> {
        let resting: Vec<Key> = self.rows.iter().filter(|row| row.state == State::Inactive).map(|row| row.key.clone()).collect();
        let at = self.position();
        let rows = event.get("agents").and_then(Value::as_array).map(Vec::as_slice).unwrap_or_default();
        self.rows = rows.iter().filter_map(Row::of).collect();
        // Newest first, and still for sessions of the same moment.
        self.rows.sort_by(|a, b| b.updated.total_cmp(&a.updated).then_with(|| a.key.cmp_parts().cmp(&b.key.cmp_parts())));
        self.more = event.get("more").and_then(Value::as_array).is_some_and(|more| !more.is_empty());
        self.keep_selection(at);
        self.rows.iter().filter(|row| row.state != State::Inactive && resting.contains(&row.key)).map(|row| row.key.clone()).collect()
    }

    /// The sections that hold something, each with its sessions.
    fn sections(&self) -> Vec<(Section, Vec<&Row>)> {
        let pick = |wanted: &dyn Fn(&Row) -> bool| self.rows.iter().filter(|row| wanted(row)).collect::<Vec<_>>();
        let mut pinned = pick(&|row| row.pinned);
        // Among the pinned, too, who waits comes first.
        pinned.sort_by_key(|row| row.state);
        let mut sections = vec![
            (Section::Pinned, pinned),
            (Section::Waiting, pick(&|row| !row.pinned && row.state == State::NeedsYou)),
            (Section::Working, pick(&|row| !row.pinned && row.state == State::Working)),
        ];
        let resting = pick(&|row| !row.pinned && matches!(row.state, State::Ready | State::Inactive));
        let mut folders: Vec<&str> = Vec::new();
        for row in &resting {
            if !folders.contains(&row.key.workspace.as_str()) {
                folders.push(&row.key.workspace);
            }
        }
        folders.sort_by_key(|folder| *folder != self.here.workspace);
        for folder in folders {
            let mut own: Vec<&Row> = resting.iter().copied().filter(|row| row.key.workspace == folder).collect();
            own.sort_by_key(|row| row.state);
            sections.push((Section::Project(folder.to_string()), own));
        }
        sections.retain(|(_, rows)| !rows.is_empty());
        sections
    }

    pub fn entries(&self) -> Vec<Entry<'_>> {
        let mut entries = Vec::new();
        for (section, rows) in self.sections() {
            entries.push(Entry::Heading(section));
            entries.extend(rows.into_iter().map(Entry::Session));
        }
        if self.more {
            entries.push(Entry::More);
        }
        entries
    }

    /// What can be selected, in the order on screen.
    pub fn choices(&self) -> Vec<Selected> {
        let choice = |entry: Entry| match entry {
            Entry::Heading(_) => None,
            Entry::Session(row) => Some(Selected::Session(row.key.clone())),
            Entry::More => Some(Selected::More),
        };
        self.entries().into_iter().filter_map(choice).collect()
    }

    fn position(&self) -> Option<usize> {
        let selected = self.selected.as_ref()?;
        self.choices().iter().position(|choice| choice == selected)
    }

    /// The selection stays on its session. One that left the list gives its place to the
    /// neighbour; the first choice is who waits, then an unseen result, then this window's own.
    fn keep_selection(&mut self, was_at: Option<usize>) {
        let choices = self.choices();
        if self.selected.as_ref().is_some_and(|selected| choices.contains(selected)) {
            return;
        }
        self.selected = match was_at {
            Some(at) => choices.get(at.min(choices.len().saturating_sub(1))).cloned(),
            None => self.first_choice().or_else(|| choices.first().cloned()),
        };
    }

    fn first_choice(&self) -> Option<Selected> {
        let shown: Vec<&Row> = self.sections().into_iter().flat_map(|(_, rows)| rows).collect();
        let row = shown
            .iter()
            .find(|row| row.state == State::NeedsYou)
            .or_else(|| shown.iter().find(|row| row.unseen))
            .or_else(|| shown.iter().find(|row| row.key == self.here))?;
        Some(Selected::Session(row.key.clone()))
    }

    pub fn step(&mut self, by: isize) {
        let choices = self.choices();
        if choices.is_empty() {
            return;
        }
        let at = self.position().unwrap_or(0);
        let next = at.saturating_add_signed(by).min(choices.len() - 1);
        self.selected = choices.into_iter().nth(next);
    }

    pub fn selected_row(&self) -> Option<&Row> {
        let Some(Selected::Session(key)) = &self.selected else { return None };
        self.row(key)
    }

    pub fn row(&self, key: &Key) -> Option<&Row> {
        self.rows.iter().find(|row| row.key == *key)
    }
}

impl Key {
    fn cmp_parts(&self) -> (&str, &str) {
        (&self.workspace, &self.session)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn row(workspace: &str, session: &str, state: &str, updated: f64) -> Value {
        json!({"workspace": workspace, "session": session, "title": session, "state": state, "updated_at": updated, "used": true})
    }

    fn key(workspace: &str, session: &str) -> Key {
        Key { workspace: workspace.to_string(), session: session.to_string() }
    }

    fn list(rows: Vec<Value>) -> List {
        let mut list = List::new(key("/home", "mine"));
        list.update(&json!({"agents": rows, "more": []}));
        list
    }

    fn told(list: &List) -> Vec<String> {
        let words = |entry: Entry| match entry {
            Entry::Heading(Section::Pinned) => "[pinned]".to_string(),
            Entry::Heading(Section::Waiting) => "[waiting]".to_string(),
            Entry::Heading(Section::Working) => "[working]".to_string(),
            Entry::Heading(Section::Project(folder)) => format!("[{folder}]"),
            Entry::Session(row) => row.key.session.clone(),
            Entry::More => "more".to_string(),
        };
        list.entries().into_iter().map(words).collect()
    }

    fn selected(list: &List) -> &str {
        &list.selected_row().unwrap().key.session
    }

    #[test]
    fn who_waits_comes_first_then_who_works_then_the_rest_by_project() {
        let mut pinned = row("/other", "kept", "inactive", 1.0);
        pinned["pinned"] = json!(true);
        let list = list(vec![
            row("/other", "far", "ready", 9.0),
            row("/home", "old", "inactive", 8.0),
            row("/home", "idle", "ready", 2.0),
            row("/other", "busy", "working", 3.0),
            row("/home", "asks", "needs_you", 4.0),
            pinned,
        ]);
        assert_eq!(
            told(&list),
            ["[pinned]", "kept", "[waiting]", "asks", "[working]", "busy", "[/home]", "idle", "old", "[/other]", "far"]
        );
    }

    #[test]
    fn the_first_selection_is_who_waits_then_a_result_not_seen_then_this_window() {
        let mine = row("/home", "mine", "ready", 9.0);
        let mut done = row("/home", "done", "ready", 2.0);
        done["unseen"] = json!(true);
        let asks = row("/home", "asks", "needs_you", 1.0);
        assert_eq!(selected(&list(vec![mine.clone(), done.clone(), asks])), "asks");
        assert_eq!(selected(&list(vec![mine.clone(), done])), "done");
        assert_eq!(selected(&list(vec![row("/home", "new", "ready", 10.0), mine])), "mine");
    }

    #[test]
    fn the_selection_stays_on_its_session_and_a_neighbour_takes_a_gone_ones_place() {
        let mut list = list(vec![row("/home", "a", "ready", 3.0), row("/home", "b", "ready", 2.0), row("/home", "c", "ready", 1.0)]);
        list.step(1);
        assert_eq!(selected(&list), "b");
        let moved = json!({"agents": [row("/home", "b", "needs_you", 9.0), row("/home", "a", "ready", 3.0), row("/home", "c", "ready", 1.0)]});
        list.update(&moved);
        assert_eq!((selected(&list), told(&list)[1].as_str()), ("b", "b"));
        list.update(&json!({"agents": [row("/home", "a", "ready", 3.0), row("/home", "c", "ready", 1.0)]}));
        assert_eq!(selected(&list), "a", "the place it had at the top");
        list.step(1);
        list.update(&json!({"agents": [row("/home", "a", "ready", 3.0)]}));
        assert_eq!(selected(&list), "a");
    }

    #[test]
    fn a_session_nothing_was_said_in_is_not_listed() {
        let mut untouched = row("/home", "fresh", "ready", 1.0);
        untouched["used"] = json!(false);
        assert!(told(&list(vec![untouched, row("/home", "?4", "ready", 1.0)])).is_empty());
    }

    #[test]
    fn older_sessions_are_asked_for_at_the_end() {
        let mut list = list(vec![row("/home", "a", "ready", 1.0)]);
        list.update(&json!({"agents": [row("/home", "a", "ready", 1.0)], "more": ["/home"]}));
        list.step(5);
        assert_eq!(list.selected, Some(Selected::More));
    }

    #[test]
    fn a_session_that_got_a_core_is_named_once() {
        let mut list = list(vec![row("/home", "a", "inactive", 1.0)]);
        let woke = json!({"agents": [row("/home", "a", "working", 2.0)]});
        assert_eq!(list.update(&woke), [key("/home", "a")]);
        assert!(list.update(&woke).is_empty());
    }
}
