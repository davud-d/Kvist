// The model behind the list of sessions (agents.rs): what the hub said about each one, the tabs that filter them,
// the groups they are shown in and the row that is selected. Nothing here draws or talks to anybody.

use std::collections::HashMap;

use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(crate) enum State {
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

pub(crate) const STATES: [State; 4] = [State::NeedsYou, State::Working, State::Ready, State::Inactive];

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(crate) struct Key {
    pub(crate) workspace: String,
    pub(crate) session: String,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Agent {
    pub(crate) key: Key,
    pub(crate) title: String,
    pub(crate) state: State,
    /// What it does now (`doing` of the hub's row), `Null` when nothing.
    pub(crate) doing: Value,
    /// The question it waits with.
    pub(crate) question: String,
    pub(crate) updated: f64,
    pub(crate) unseen: bool,
    pub(crate) pinned: bool,
    /// It works in its own copy of the project.
    pub(crate) worktree: bool,
}

impl Agent {
    fn of(row: &Value) -> Option<Agent> {
        let text = |key: &str| row.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        let flag = |key: &str| row.get(key).and_then(Value::as_bool).unwrap_or(false);
        let key = Key { workspace: text("workspace"), session: text("session") };
        // A folder whose state is still being asked about has no session yet.
        if key.session.is_empty() || key.session.starts_with('?') {
            return None;
        }
        Some(Agent {
            key,
            title: text("title"),
            state: State::of(&text("state")),
            doing: row.get("doing").cloned().unwrap_or(Value::Null),
            question: text("question"),
            updated: row.get("updated_at").and_then(Value::as_f64).unwrap_or(0.0),
            unseen: flag("unseen"),
            pinned: flag("pinned"),
            worktree: flag("worktree"),
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Grouping {
    Project,
    State,
}

/// The heading of a group.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Heading {
    Pinned,
    Project(String),
    State(State),
}

/// One thing in the list, from top to bottom.
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Item {
    Heading(Heading, usize),
    Agent(Agent),
    /// Older sessions are on the disk; choosing it asks for them.
    More,
}

/// What the selection stands on; it stays on its session while the list moves around it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Selected {
    Agent(Key),
    More,
}

pub(crate) struct AgentsList {
    agents: Vec<Agent>,
    more: bool,
    pub(crate) tab: Option<State>,
    pub(crate) grouping: Grouping,
    pub(crate) selected: Option<Selected>,
    /// The folder the person is in: its group comes first.
    home: String,
}

impl AgentsList {
    pub(crate) fn new(home: String, current: Option<String>) -> AgentsList {
        let selected = current.map(|session| Selected::Agent(Key { workspace: home.clone(), session }));
        AgentsList { agents: Vec::new(), more: false, tab: None, grouping: Grouping::Project, selected, home }
    }

    /// Takes the hub's list; returns the sessions that got a core since the last one.
    pub(crate) fn update(&mut self, event: &Value) -> Vec<Key> {
        let before: HashMap<Key, State> = self.agents.iter().map(|agent| (agent.key.clone(), agent.state)).collect();
        let rows = event.get("agents").and_then(Value::as_array).map(Vec::as_slice).unwrap_or_default();
        self.agents = rows.iter().filter_map(Agent::of).collect();
        // Newest first, and still for sessions of the same moment.
        self.agents.sort_by(|a, b| b.updated.total_cmp(&a.updated).then_with(|| a.key.session.cmp(&b.key.session)));
        self.more = event.get("more").and_then(Value::as_array).is_some_and(|more| !more.is_empty());
        self.keep_selection();
        let woke = |agent: &&Agent| agent.state != State::Inactive && before.get(&agent.key) == Some(&State::Inactive);
        self.agents.iter().filter(woke).map(|agent| agent.key.clone()).collect()
    }

    pub(crate) fn count(&self, tab: Option<State>) -> usize {
        self.agents.iter().filter(|agent| tab.is_none_or(|state| agent.state == state)).count()
    }

    pub(crate) fn items(&self) -> Vec<Item> {
        let shown: Vec<&Agent> = self.agents.iter().filter(|agent| self.tab.is_none_or(|state| agent.state == state)).collect();
        let mut groups: Vec<(Heading, Vec<&Agent>)> = Vec::new();
        let pinned: Vec<&Agent> = shown.iter().copied().filter(|agent| agent.pinned).collect();
        if !pinned.is_empty() {
            groups.push((Heading::Pinned, pinned));
        }
        let rest: Vec<&Agent> = shown.into_iter().filter(|agent| !agent.pinned).collect();
        match self.grouping {
            Grouping::State => {
                for state in STATES {
                    groups.push((Heading::State(state), rest.iter().copied().filter(|agent| agent.state == state).collect()));
                }
            }
            Grouping::Project => {
                let mut folders: Vec<&str> = Vec::new();
                for agent in &rest {
                    if !folders.contains(&agent.key.workspace.as_str()) {
                        folders.push(&agent.key.workspace);
                    }
                }
                folders.sort_by_key(|folder| *folder != self.home);
                for folder in folders {
                    let own = rest.iter().copied().filter(|agent| agent.key.workspace == folder).collect();
                    groups.push((Heading::Project(folder.to_string()), own));
                }
            }
        }
        let mut items = Vec::new();
        for (heading, agents) in groups.into_iter().filter(|(_, agents)| !agents.is_empty()) {
            items.push(Item::Heading(heading, agents.len()));
            items.extend(agents.into_iter().cloned().map(Item::Agent));
        }
        // What is older has no core: under the tabs of running work there is nothing more to show.
        if self.more && matches!(self.tab, None | Some(State::Inactive)) {
            items.push(Item::More);
        }
        items
    }

    fn choices(&self) -> Vec<Selected> {
        let choice = |item: Item| match item {
            Item::Heading(..) => None,
            Item::Agent(agent) => Some(Selected::Agent(agent.key)),
            Item::More => Some(Selected::More),
        };
        self.items().into_iter().filter_map(choice).collect()
    }

    fn keep_selection(&mut self) {
        let choices = self.choices();
        if !self.selected.as_ref().is_some_and(|selected| choices.contains(selected)) {
            self.selected = choices.into_iter().next();
        }
    }

    pub(crate) fn step(&mut self, by: isize) {
        let choices = self.choices();
        if choices.is_empty() {
            return;
        }
        let at = self.selected.as_ref().and_then(|selected| choices.iter().position(|choice| choice == selected)).unwrap_or(0);
        let next = at.saturating_add_signed(by).min(choices.len() - 1);
        self.selected = choices.into_iter().nth(next);
    }

    pub(crate) fn turn_tab(&mut self, forward: bool) {
        let tabs = [None, Some(STATES[0]), Some(STATES[1]), Some(STATES[2]), Some(STATES[3])];
        let at = tabs.iter().position(|tab| *tab == self.tab).unwrap_or(0);
        let next = if forward { (at + 1).min(tabs.len() - 1) } else { at.saturating_sub(1) };
        self.tab = tabs[next];
        self.keep_selection();
    }

    pub(crate) fn turn_grouping(&mut self) {
        self.grouping = match self.grouping {
            Grouping::Project => Grouping::State,
            Grouping::State => Grouping::Project,
        };
    }

    pub(crate) fn selected_agent(&self) -> Option<&Agent> {
        let Some(Selected::Agent(key)) = &self.selected else { return None };
        self.agents.iter().find(|agent| agent.key == *key)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn row(workspace: &str, session: &str, state: &str, updated: f64) -> Value {
        json!({"workspace": workspace, "session": session, "title": session, "state": state, "updated_at": updated})
    }

    fn list(rows: Vec<Value>) -> AgentsList {
        let mut list = AgentsList::new("/home".to_string(), None);
        list.update(&json!({"agents": rows, "more": []}));
        list
    }

    fn told(list: &AgentsList) -> Vec<String> {
        let words = |item: Item| match item {
            Item::Heading(Heading::Pinned, n) => format!("pinned {n}"),
            Item::Heading(Heading::Project(folder), n) => format!("{folder} {n}"),
            Item::Heading(Heading::State(state), n) => format!("{state:?} {n}"),
            Item::Agent(agent) => agent.key.session,
            Item::More => "more".to_string(),
        };
        list.items().into_iter().map(words).collect()
    }

    #[test]
    fn the_folder_one_is_in_comes_first_and_the_newest_session_in_it() {
        let list = list(vec![row("/other", "o", "ready", 9.0), row("/home", "old", "inactive", 1.0), row("/home", "new", "working", 5.0)]);
        assert_eq!(told(&list), ["/home 2", "new", "old", "/other 1", "o"]);
    }

    #[test]
    fn pinned_sessions_have_a_group_of_their_own() {
        let mut pinned = row("/other", "o", "inactive", 1.0);
        pinned["pinned"] = json!(true);
        assert_eq!(told(&list(vec![row("/home", "a", "ready", 2.0), pinned])), ["pinned 1", "o", "/home 1", "a"]);
    }

    #[test]
    fn a_tab_shows_its_state_only_and_counts_do_not_change_with_it() {
        let mut list = list(vec![row("/home", "a", "needs_you", 1.0), row("/home", "b", "inactive", 2.0)]);
        list.turn_tab(true);
        assert_eq!(told(&list), ["/home 1", "a"]);
        assert_eq!((list.count(None), list.count(Some(State::NeedsYou)), list.count(Some(State::Working))), (2, 1, 0));
        list.turn_tab(false);
        list.turn_tab(false);
        assert_eq!(list.tab, None);
    }

    #[test]
    fn the_selection_stays_on_its_session_when_the_list_moves() {
        let mut list = list(vec![row("/home", "a", "ready", 2.0), row("/home", "b", "ready", 1.0)]);
        list.step(1);
        list.update(&json!({"agents": [row("/home", "b", "working", 9.0), row("/home", "a", "ready", 2.0)], "more": []}));
        assert_eq!(list.selected_agent().unwrap().key.session, "b");
        list.update(&json!({"agents": [row("/home", "a", "ready", 2.0)], "more": []}));
        assert_eq!(list.selected_agent().unwrap().key.session, "a");
    }

    #[test]
    fn more_is_the_last_choice_and_only_where_older_ones_would_show() {
        let mut list = AgentsList::new("/home".to_string(), None);
        list.update(&json!({"agents": [row("/home", "a", "ready", 2.0)], "more": ["/home"]}));
        list.step(5);
        assert_eq!(list.selected, Some(Selected::More));
        list.turn_tab(true);
        assert!(told(&list).is_empty());
    }

    #[test]
    fn a_session_that_got_a_core_is_named_once() {
        let mut list = list(vec![row("/home", "a", "inactive", 2.0)]);
        let woke = json!({"agents": [row("/home", "a", "working", 3.0)], "more": []});
        assert_eq!(list.update(&woke).len(), 1);
        assert!(list.update(&woke).is_empty());
    }

    #[test]
    fn a_folder_without_a_session_yet_is_not_listed() {
        assert!(told(&list(vec![row("/home", "?4", "ready", 1.0)])).is_empty());
    }
}
