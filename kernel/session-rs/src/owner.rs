//! The owner mark of a `.kvist` folder Kvist created itself.
//!
//! A `.kvist` that arrived with a cloned project is foreign, and the core asks the person
//! whether to trust it. Kvist's own folder therefore carries `owner`: one line
//! `kvist-owner-v1 <nonce> <mac>`, where the mac is HMAC-SHA256 over `kvist-owner-v1:<nonce>`
//! keyed with `<config dir>/state_key`. This program creates `.kvist` before any core exists,
//! so it writes the mark exactly as `kernel/sandbox/workspace_state.py` does (the two
//! formats are byte-compatible). An existing `.kvist` is never touched here: the core decides
//! about folders it did not see being created.

use std::fs;
use std::io::{self, Write};
use std::path::Path;
use std::thread::sleep;
use std::time::Duration;

use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;

use crate::config;
use crate::durable;
use crate::error::{OpError, Result};
use crate::sys;

const KEY_FILE: &str = "state_key";
const OWNER_FILE: &str = "owner";
const OWNER_TAG: &str = "kvist-owner-v1";
const STATE_FOLDER: &str = ".kvist";
const TEMP_PREFIX: &str = ".kvist.tmp-";
const KEY_BYTES: usize = 32;
/// A key another process is still writing reads short; it gets this long to finish.
const KEY_WAIT_STEPS: u32 = 50;
const KEY_WAIT_STEP: Duration = Duration::from_millis(10);

fn storage_error(what: &str) -> OpError {
    OpError::Storage(what.to_string())
}

fn random_bytes() -> Result<[u8; KEY_BYTES]> {
    let mut bytes = [0u8; KEY_BYTES];
    getrandom::getrandom(&mut bytes).map_err(|_| storage_error("Cannot get random bytes for the workspace owner mark"))?;
    Ok(bytes)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// Exactly `2 * N` lowercase hex digits, or nothing.
fn unhex<const N: usize>(text: &str) -> Option<[u8; N]> {
    let digits = text.as_bytes();
    if digits.len() != 2 * N {
        return None;
    }
    let value = |digit: u8| match digit {
        b'0'..=b'9' => Some(digit - b'0'),
        b'a'..=b'f' => Some(digit - b'a' + 10),
        _ => None,
    };
    let mut bytes = [0u8; N];
    for (index, pair) in digits.chunks(2).enumerate() {
        bytes[index] = value(pair[0])? << 4 | value(pair[1])?;
    }
    Some(bytes)
}

fn mac_hex(key: &[u8], nonce_hex: &str) -> String {
    let mut mac = <Hmac<Sha256> as KeyInit>::new_from_slice(key).expect("HMAC accepts a key of any length");
    mac.update(format!("{OWNER_TAG}:{nonce_hex}").as_bytes());
    hex(&mac.finalize().into_bytes())
}

/// The content of an `owner` file.
fn owner_line(key: &[u8], nonce: &[u8; KEY_BYTES]) -> String {
    let nonce_hex = hex(nonce);
    format!("{OWNER_TAG} {nonce_hex} {}\n", mac_hex(key, &nonce_hex))
}

fn read_key(path: &Path) -> Result<[u8; KEY_BYTES]> {
    let mut text = String::new();
    for _ in 0..KEY_WAIT_STEPS {
        text = fs::read_to_string(path).map_err(|_| storage_error("Cannot read the state key"))?;
        if text.len() > 2 * KEY_BYTES {
            break;
        }
        sleep(KEY_WAIT_STEP);
    }
    text.strip_suffix('\n')
        .and_then(unhex::<KEY_BYTES>)
        .ok_or_else(|| OpError::Storage(format!("The state key {} is malformed; it was not replaced", path.display())))
}

/// The key of `config_dir`: created once, race-free, and read ever after. A malformed one is an error.
fn load_or_create_key(config_dir: &Path) -> Result<[u8; KEY_BYTES]> {
    let path = config_dir.join(KEY_FILE);
    if path.exists() {
        return read_key(&path);
    }
    if !config_dir.exists() {
        fs::create_dir_all(config_dir).map_err(|_| storage_error("Cannot create the config folder"))?;
        sys::set_private_directory(config_dir).map_err(|_| storage_error("Cannot secure the config folder"))?;
    }
    let mut options = sys::private_options();
    options.write(true).create_new(true);
    let mut file = match options.open(&path) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => return read_key(&path),
        Err(_) => return Err(storage_error("Cannot create the state key")),
    };
    let key = random_bytes()?;
    file.write_all(format!("{}\n", hex(&key)).as_bytes()).map_err(|_| storage_error("Cannot write the state key"))?;
    file.sync_all().map_err(|_| storage_error("Cannot write the state key"))?;
    Ok(key)
}

fn exists_at(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok()
}

fn write_owner(folder: &Path, key: &[u8]) -> Result<()> {
    let line = owner_line(key, &random_bytes()?);
    let mut options = sys::private_options();
    options.write(true).create_new(true);
    let mut file = options.open(folder.join(OWNER_FILE)).map_err(|_| storage_error("Cannot create the owner mark"))?;
    file.write_all(line.as_bytes()).map_err(|_| storage_error("Cannot write the owner mark"))?;
    file.sync_all().map_err(|_| storage_error("Cannot write the owner mark"))
}

/// Create `<workspace>/.kvist` with its owner mark, all at once, when it does not exist.
/// Anything already there is left alone. `config_dir` is where `state_key` lives.
fn ensure_in(workspace: &Path, config_dir: &Path) -> Result<()> {
    let state = workspace.join(STATE_FOLDER);
    if exists_at(&state) {
        return Ok(());
    }
    // With the workspace at HOME the state folder is the config folder: no mark in there.
    if durable::absolute(config_dir)? == durable::absolute(&state)? {
        return Ok(());
    }
    let key = load_or_create_key(config_dir)?;
    let temporary = workspace.join(format!("{TEMP_PREFIX}{}", hex(&random_bytes()?[..8])));
    sys::create_private_directory(&temporary).map_err(|_| storage_error("Cannot create the workspace state folder"))?;
    let placed = write_owner(&temporary, &key).map_err(Some).and_then(|()| match fs::rename(&temporary, &state) {
        Ok(()) => Ok(()),
        // Another process won the race: its folder stands, ours goes.
        Err(_) if exists_at(&state) => Err(None),
        Err(error) => Err(Some(OpError::os(&error, &state))),
    });
    match placed {
        Ok(()) => Ok(()),
        Err(failure) => {
            let _ = fs::remove_dir_all(&temporary);
            failure.map_or(Ok(()), Err)
        }
    }
}

/// `workspace_state.classify(workspace) == OWNED`: `.kvist` is this computer's own (its mark verifies
/// with the state key) or is the config folder itself. Reads only; never creates the key.
pub fn is_owned(workspace: &Path) -> bool {
    const MAX_OWNER_BYTES: u64 = 4096;
    let state = workspace.join(STATE_FOLDER);
    let Ok(info) = fs::symlink_metadata(&state) else { return false };
    let Ok((config_file, _)) = config::config_path_and_boundary() else { return false };
    let Some(config_dir) = config_file.parent() else { return false };
    if let (Ok(a), Ok(b)) = (fs::canonicalize(&state), fs::canonicalize(config_dir))
        && a == b
    {
        return true;
    }
    if !info.is_dir() {
        return false;
    }
    let key_path = config_dir.join(KEY_FILE);
    let Ok(key) = fs::read_to_string(&key_path) else { return false };
    let Some(key) = key.strip_suffix('\n').and_then(unhex::<KEY_BYTES>) else { return false };
    let owner = state.join(OWNER_FILE);
    match fs::symlink_metadata(&owner) {
        Ok(meta) if meta.is_file() && meta.len() <= MAX_OWNER_BYTES => {}
        _ => return false,
    }
    let Ok(raw) = fs::read_to_string(&owner) else { return false };
    let Some(line) = raw.strip_suffix('\n') else { return false };
    let parts: Vec<&str> = line.split(' ').collect();
    let [tag, nonce, claimed] = parts[..] else { return false };
    tag == OWNER_TAG
        && unhex::<KEY_BYTES>(nonce).is_some()
        && unhex::<KEY_BYTES>(claimed).is_some()
        && claimed == mac_hex(&key, nonce)
}

/// Call before anything creates or writes under `<workspace>/.kvist`.
pub fn ensure_state_folder(workspace: &Path) -> Result<()> {
    if exists_at(&workspace.join(STATE_FOLDER)) {
        return Ok(());
    }
    let (config_file, _) = config::config_path_and_boundary()?;
    let config_dir = config_file.parent().ok_or_else(|| storage_error("The config folder is unavailable"))?;
    ensure_in(workspace, config_dir)
}

#[cfg(test)]
mod tests {
    use std::hash::{BuildHasher, Hasher};
    use std::path::PathBuf;

    use super::*;

    fn scratch(label: &str) -> PathBuf {
        let random = std::collections::hash_map::RandomState::new().build_hasher().finish();
        let path = std::env::temp_dir().join(format!("kvist-owner-{label}-{random:016x}"));
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn verifies(owner: &str, key: &[u8]) -> bool {
        let parts: Vec<&str> = owner.strip_suffix('\n').unwrap_or("-").split(' ').collect();
        let [tag, nonce, mac] = parts[..] else { return false };
        tag == OWNER_TAG && unhex::<KEY_BYTES>(nonce).is_some() && mac == mac_hex(key, nonce)
    }

    #[test]
    fn hmac_matches_rfc_4231_case_2() {
        let mut mac = <Hmac<Sha256> as KeyInit>::new_from_slice(b"Jefe").unwrap();
        mac.update(b"what do ya want for nothing?");
        assert_eq!(hex(&mac.finalize().into_bytes()), "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");
    }

    #[test]
    fn a_known_key_and_nonce_give_a_known_mac() {
        let key: Vec<u8> = (0u8..32).collect();
        let nonce: [u8; 32] = std::array::from_fn(|index| 0xff - index as u8);
        let nonce_hex = hex(&nonce);
        assert_eq!(nonce_hex, "fffefdfcfbfaf9f8f7f6f5f4f3f2f1f0efeeedecebeae9e8e7e6e5e4e3e2e1e0");
        assert_eq!(
            owner_line(&key, &nonce),
            format!("kvist-owner-v1 {nonce_hex} 309b5877652360d6165106c41b5cc68b899973aadf356cc53a93250ecab9c121\n")
        );
    }

    #[test]
    fn an_absent_state_folder_is_created_with_a_verifying_owner() {
        let (workspace, config) = (scratch("ws"), scratch("cfg"));
        ensure_in(&workspace, &config).unwrap();
        let owner = fs::read_to_string(workspace.join(".kvist").join("owner")).unwrap();
        let key = read_key(&config.join("state_key")).unwrap();
        assert!(verifies(&owner, &key), "{owner}");
        let leftovers = fs::read_dir(&workspace).unwrap().filter(|entry| entry.as_ref().unwrap().file_name().to_string_lossy().starts_with(TEMP_PREFIX)).count();
        assert_eq!(leftovers, 0);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = |path: PathBuf| fs::metadata(path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode(workspace.join(".kvist")), 0o700);
            assert_eq!(mode(workspace.join(".kvist").join("owner")), 0o600);
            assert_eq!(mode(config.join("state_key")), 0o600);
        }
    }

    #[test]
    fn an_existing_state_folder_is_left_untouched() {
        let (workspace, config) = (scratch("ws"), scratch("cfg"));
        fs::create_dir(workspace.join(".kvist")).unwrap();
        ensure_in(&workspace, &config).unwrap();
        assert_eq!(fs::read_dir(workspace.join(".kvist")).unwrap().count(), 0);
        assert!(!config.join("state_key").exists());
    }

    #[test]
    fn concurrent_creation_leaves_one_folder_with_one_valid_owner() {
        let (workspace, config) = (scratch("ws"), scratch("cfg"));
        let threads: Vec<_> = (0..8)
            .map(|_| {
                let (workspace, config) = (workspace.clone(), config.clone());
                std::thread::spawn(move || ensure_in(&workspace, &config))
            })
            .collect();
        for thread in threads {
            thread.join().unwrap().unwrap();
        }
        let names: Vec<_> = fs::read_dir(&workspace).unwrap().map(|entry| entry.unwrap().file_name()).collect();
        assert_eq!(names, vec![std::ffi::OsString::from(".kvist")]);
        let owner = fs::read_to_string(workspace.join(".kvist").join("owner")).unwrap();
        assert!(verifies(&owner, &read_key(&config.join("state_key")).unwrap()));
    }

    #[test]
    fn the_config_folder_as_state_folder_gets_no_mark() {
        let home = scratch("home");
        ensure_in(&home, &home.join(".kvist")).unwrap();
        assert!(!home.join(".kvist").exists());
        assert!(!home.join(".kvist").join("owner").exists());
    }

    #[test]
    fn the_key_is_created_once_and_reused() {
        let config = scratch("cfg").join("nested");
        let first = load_or_create_key(&config).unwrap();
        let text = fs::read_to_string(config.join("state_key")).unwrap();
        assert_eq!(text.len(), 65);
        assert!(text.ends_with('\n') && text[..64].bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase()));
        assert_eq!(load_or_create_key(&config).unwrap(), first);
        assert_eq!(fs::read_to_string(config.join("state_key")).unwrap(), text);
    }

    #[test]
    fn a_malformed_key_is_an_error_and_stays() {
        let config = scratch("cfg");
        fs::write(config.join("state_key"), "not a key\n").unwrap();
        assert!(load_or_create_key(&config).is_err());
        assert_eq!(fs::read_to_string(config.join("state_key")).unwrap(), "not a key\n");
        let workspace = scratch("ws");
        assert!(ensure_in(&workspace, &config).is_err());
        assert!(!workspace.join(".kvist").exists());
    }
}
