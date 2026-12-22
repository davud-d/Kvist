// Winter, and what `/snow` chose: a one-word file beside the config, read by every interface of this
// computer (TypeScript twin: frontends/tui/ink/snow-choice.ts). Without the file the season decides,
// so it snows in winter by itself.

use std::io;
use std::path::{Path, PathBuf};

use chrono::Datelike;

/// By the calendar, unless `KVIST_WINTER=1/0` overrides it.
pub fn winter() -> bool {
    match std::env::var("KVIST_WINTER").as_deref() {
        Ok("1") => true,
        Ok("0") => false,
        _ => winter_in(&chrono::Local::now()),
    }
}

/// December to the end of February, the whole of it.
pub fn winter_in(today: &impl Datelike) -> bool {
    matches!(today.month(), 12 | 1 | 2)
}

fn file() -> Option<PathBuf> {
    let set = |name: &str| std::env::var_os(name).filter(|value| !value.is_empty()).map(PathBuf::from);
    let dir = set("KVIST_CONFIG_DIR").or_else(|| set("HOME").or_else(|| set("USERPROFILE")).map(|home| home.join(".kvist")))?;
    Some(dir.join("snow"))
}

pub fn snow_wanted() -> bool {
    file().map_or_else(winter, |file| wanted_in(&file, winter()))
}

pub fn save_snow(on: bool) -> io::Result<()> {
    let file = file().ok_or_else(|| io::Error::other("no home folder"))?;
    save_in(&file, on, winter())
}

fn wanted_in(file: &Path, winter: bool) -> bool {
    // No file, or one that cannot be read: nobody chose.
    match std::fs::read_to_string(file).unwrap_or_default().trim() {
        "on" => true,
        "off" => false,
        _ => winter,
    }
}

/// The season's own answer is kept as no choice at all: snow turned back on in December must not
/// fall in July.
fn save_in(file: &Path, on: bool, winter: bool) -> io::Result<()> {
    if on == winter {
        return match std::fs::remove_file(file) {
            Err(error) if error.kind() != io::ErrorKind::NotFound => Err(error),
            _ => Ok(()),
        };
    }
    if let Some(dir) = file.parent() {
        std::fs::create_dir_all(dir)?;
    }
    std::fs::write(file, if on { "on\n" } else { "off\n" })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_season_decides_until_someone_chooses_and_its_own_answer_is_no_choice() {
        let dir = std::env::temp_dir().join(format!("kvist-season-{}-{}", env!("CARGO_PKG_NAME"), std::process::id()));
        let file = dir.join("snow");
        assert!(wanted_in(&file, true) && !wanted_in(&file, false));
        save_in(&file, false, true).unwrap();
        assert!(!wanted_in(&file, true));
        save_in(&file, true, true).unwrap();
        assert!(!file.exists());
        save_in(&file, true, false).unwrap();
        assert!(wanted_in(&file, false));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
