//! What the pill says, how its line is cut and how long an answer stays open.
use crate::scene::{Phase, State};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Source {
    #[default]
    Status,
    Speech,
    Task,
}

/// The line of the pill: confirmed text and the tail still being heard.
pub fn label(s: &State) -> (Source, String, String) {
    let status = |text: &str| (Source::Status, text.to_owned(), String::new());
    if !s.session {
        return status(&s.title);
    }
    // The question itself: "need your word" would invite an answer by voice,
    // and a voice is not consent.
    if let Some(ask) = &s.ask {
        return status(&one_line(&ask.title));
    }
    if !s.heard.is_empty() || !s.hearing.is_empty() {
        let heard = one_line(&s.heard);
        let mut hearing = one_line(&s.hearing);
        let glued = hearing.starts_with(|c: char| c.is_whitespace() || c.is_ascii_punctuation());
        if !heard.is_empty() && !hearing.is_empty() && !glued && !heard.ends_with(' ') {
            hearing.insert(0, ' ');
        }
        return (Source::Speech, heard, hearing);
    }
    if !s.task.is_empty() {
        return (Source::Task, one_line(&s.task), String::new());
    }
    status(match s.phase {
        Phase::Listening => s.tr("Listening", "Слушаю"),
        Phase::Thinking => s.tr("Thinking", "Думаю"),
        Phase::Acting => s.tr("Working", "Делаю"),
        Phase::Asking => s.tr("Need your OK", "Нужно твоё слово"),
        Phase::Connecting => s.tr("Connecting", "Подключаюсь"),
        Phase::Off => s.tr("Microphone off", "Микрофон выключен"),
    })
}

fn one_line(text: &str) -> String {
    text.replace(['\n', '\r', '\t'], " ")
}

/// Drop the beginning until the line fits: the last words matter most.
pub fn clip_start(heard: &str, hearing: &str, fits: impl Fn(&str) -> bool) -> (String, String) {
    let all = format!("{heard}{hearing}");
    if fits(&all) {
        return (heard.to_owned(), hearing.to_owned());
    }
    let starts: Vec<usize> = all.char_indices().map(|(i, _)| i).skip(1).collect();
    let cut = starts.partition_point(|&i| !fits(&format!("…{}", &all[i..])));
    let mut from = starts.get(cut).copied().unwrap_or(all.len());
    // Half a word reads as another word. Only one longer than the line is cut.
    let word = |i: usize| {
        all[..i].ends_with(char::is_whitespace) && !all[i..].starts_with(char::is_whitespace)
    };
    if let Some(&start) = starts.iter().find(|&&i| i >= from && word(i)) {
        from = start;
    }
    if from < heard.len() {
        (format!("…{}", &heard[from..]), hearing.to_owned())
    } else {
        (String::new(), format!("…{}", &all[from..]))
    }
}

/// Seconds an answer stays open: 60 ms a character, between 4 and 12.
pub fn read_time(note: &str) -> f64 {
    (note.chars().count() as f64 * 0.06).clamp(4., 12.)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn new_fields_are_parsed_and_old_states_still_load() {
        let old = r#"{"mode":"pill","title":"Kvist","body":"","thought":"","steps":[],"mic":"",
            "busy":true,"description":"","live":false,"pinned":true,"ru":true,"desktop":0,
            "reset":0,"release":0,"generation":0,"grid":null,"mark":null,"request":""}"#;
        let s: State = serde_json::from_str(old).unwrap();
        assert!(!s.session && s.ask.is_none() && s.phase == Phase::Off);
        assert_eq!(label(&s).1, "Kvist");
        let new = old.replacen(
            '{',
            r#"{"session":true,"phase":"listening","level":0.5,"heard":"Напиши","hearing":"Андрею",
            "task":"Письмо","note":"Готово","note_id":3,
            "ask":{"id":"7","title":"Отправить?","body":"Почта","yes":"Отправить","no":"Не надо"},"#,
            1,
        );
        let mut s: State = serde_json::from_str(&new).unwrap();
        assert!(s.phase == Phase::Listening && s.level == 0.5 && s.note_id == 3);
        assert_eq!(
            (s.note.as_str(), s.ask.as_ref().unwrap().id.as_str()),
            ("Готово", "7")
        );
        assert_eq!(label(&s).1, "Отправить?");
        s.ask = None;
        assert_eq!(
            label(&s),
            (Source::Speech, "Напиши".into(), " Андрею".into())
        );
        s.heard.clear();
        s.hearing.clear();
        assert_eq!(label(&s), (Source::Task, "Письмо".into(), String::new()));
        s.task.clear();
        assert_eq!(label(&s).1, "Слушаю");
        s.phase = Phase::Acting;
        assert_eq!(label(&s).1, "Делаю");
    }

    #[test]
    fn a_long_line_loses_its_beginning() {
        let fits = |t: &str| t.chars().count() <= 8;
        assert_eq!(
            clip_start("один", " два", fits),
            ("один".into(), " два".into())
        );
        assert_eq!(
            clip_start("раз два три", " пять", fits),
            (String::new(), "…пять".into())
        );
        assert_eq!(
            clip_start("раз два три", " и", fits),
            ("…три".into(), " и".into())
        );
        assert_eq!(
            clip_start("раз ", "четырнадцать", fits),
            (String::new(), "…надцать".into())
        );
        assert_eq!(
            clip_start("абв", "", |_| false),
            (String::new(), "…".into())
        );
    }

    #[test]
    fn an_answer_stays_as_long_as_it_reads() {
        assert_eq!(read_time("Да"), 4.);
        assert_eq!(read_time(&"a".repeat(100)), 6.);
        assert_eq!(read_time(&"a".repeat(900)), 12.);
    }
}
