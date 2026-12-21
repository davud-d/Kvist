//! `--secret-targets <workspace>`: the walk of `kernel/sandbox/secret_paths.py`, natively.
//!
//! The sandbox masks what this returns, so it answers only for a tree it classifies exactly
//! as Python does. Anything else (a symlink with a protected name, a closed folder, a name
//! Python's case folding reads differently, an error) is `None`, and Python walks the tree.
//! `kernel/tests/test_secret_walk_native.py` holds the two together.

use std::collections::{HashMap, HashSet};
use std::ffi::CString;
use std::fs;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use crate::json::{Object, Value};

const SECRET_BASENAMES: [&str; 8] =
    ["id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "credentials", ".netrc", ".npmrc", ".pypirc"];
const GIT_CREDENTIALS: &str = ".git-credentials";
const SECRET_DIR_NAMES: [&str; 5] = [".ssh", ".aws", ".gnupg", ".kube", ".azure"];
const SECRET_SUFFIXES: [&str; 5] = [".pem", ".key", ".p12", ".pfx", ".crt"];
const MASKED_DIR_NAME: &str = ".kvist";
const SKIPPED_DEPENDENCY_DIRS: [&str; 5] = ["node_modules", ".venv", "venv", ".git", ".venv-build"];

type Inode = (u64, u64);

/// Characters whose full case folding turns them into ASCII letters.
fn folds_into_ascii(character: char) -> bool {
    matches!(character, 'ß' | 'ẞ' | 'ſ' | '\u{212A}' | 'İ' | '\u{FB00}'..='\u{FB06}')
}

fn is_secret_basename(folded: &str) -> bool {
    folded == ".env"
        || folded.starts_with(".env.")
        || folded == GIT_CREDENTIALS
        || SECRET_BASENAMES.contains(&folded)
        || SECRET_SUFFIXES.iter().any(|suffix| folded.ends_with(suffix))
}

fn can_traverse(path: &Path) -> bool {
    let Ok(text) = CString::new(path.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: `text` is a NUL-terminated string that outlives the call.
    unsafe { libc::access(text.as_ptr(), libc::X_OK) == 0 }
}

fn walk(root: &Path) -> Option<(Vec<PathBuf>, Vec<PathBuf>)> {
    // SAFETY: geteuid has no preconditions and cannot fail.
    let user = unsafe { libc::geteuid() };
    let mut files: Vec<PathBuf> = Vec::new();
    let mut dirs: Vec<PathBuf> = Vec::new();
    let mut secret_inodes: HashSet<Inode> = HashSet::new();
    let mut linked: HashMap<Inode, (u64, Vec<PathBuf>)> = HashMap::new();
    let info = fs::symlink_metadata(root).ok()?;
    let mut stack = vec![(root.to_path_buf(), false, (info.dev(), info.ino()))];
    while let Some((current, in_secret, expected)) = stack.pop() {
        let info = fs::symlink_metadata(&current).ok()?;
        if (info.dev(), info.ino()) != expected || !info.is_dir() {
            return None;
        }
        if !can_traverse(&current) {
            if info.uid() != user {
                continue;
            }
            return None;
        }
        for entry in fs::read_dir(&current).ok()? {
            let entry = entry.ok()?;
            let raw = entry.file_name();
            let name = raw.to_str()?;
            let folded = name.to_ascii_lowercase();
            // Python's `.env` pattern treats a line break its own way.
            if name.chars().any(folds_into_ascii) || (folded.starts_with(".env") && name.contains('\n')) {
                return None;
            }
            let path = entry.path();
            // Relative to the open folder and without following a symlink: half the kernel's work of a full path.
            let info = entry.metadata().ok()?;
            let secret_dir = SECRET_DIR_NAMES.contains(&folded.as_str());
            let kind = info.file_type();
            if kind.is_symlink() {
                if in_secret || secret_dir || is_secret_basename(&folded) {
                    return None;
                }
                continue;
            }
            let inode = (info.dev(), info.ino());
            if kind.is_dir() {
                if !in_secret && folded == MASKED_DIR_NAME {
                    // The sandbox covers the workspace's own `.kvist` itself; a nested one is masked here.
                    if current != root || name != MASKED_DIR_NAME {
                        dirs.push(path);
                    }
                    continue;
                }
                if !in_secret && SKIPPED_DEPENDENCY_DIRS.contains(&name) {
                    continue;
                }
                if !in_secret && secret_dir {
                    dirs.push(path.clone());
                    stack.push((path, true, inode));
                    continue;
                }
                stack.push((path, in_secret, inode));
                continue;
            }
            if !kind.is_file() {
                continue;
            }
            if in_secret || is_secret_basename(&folded) {
                secret_inodes.insert(inode);
                if !in_secret {
                    files.push(path.clone());
                }
            }
            if info.nlink() > 1 {
                let names = linked.entry(inode).or_default();
                names.0 = names.0.max(info.nlink());
                names.1.push(path);
            }
        }
    }
    let mut masked: HashSet<PathBuf> = files.iter().cloned().collect();
    // A hardlink to a secret, or an inode with a name outside the walked tree, is masked too.
    for (inode, (links, paths)) in linked {
        if links <= paths.len() as u64 && !secret_inodes.contains(&inode) {
            continue;
        }
        for path in paths {
            if masked.insert(path.clone()) {
                files.push(path);
            }
        }
    }
    Some((files, dirs))
}

fn listed(paths: Vec<PathBuf>) -> Option<Value> {
    let texts: Option<Vec<Value>> = paths.iter().map(|path| path.to_str().map(Value::from)).collect();
    texts.map(Value::Array)
}

/// The masks of `workspace` as `{"files": [...], "dirs": [...]}`, or None for Python to walk it.
pub fn targets(workspace: &Path) -> Option<Object> {
    let (files, dirs) = walk(&fs::canonicalize(workspace).ok()?)?;
    Some(Object::from_pairs(vec![
        ("files".to_string(), listed(files)?),
        ("dirs".to_string(), listed(dirs)?),
    ]))
}
