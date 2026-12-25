//! The way to the hub: finding its socket, starting it when nobody listens, and the first line of a connection.

use std::io::{self, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use sha2::{Digest, Sha256};

use crate::btw::context::object;
use crate::config;
use crate::json::{Object, Value};

/// Raise when the first line, the control lines or what a list of agents sends change: hubs of two revisions live side
/// by side, and an updated window never talks to a hub that does not know its words.
const REVISION: u32 = 1;
const START_PATIENCE: Duration = Duration::from_secs(3);
/// What the hub itself runs with. A core never sees it: it gets the environment of the window that asked for it.
const HUB_ENV: [&str; 13] = [
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TMPDIR", "TZ", "XDG_RUNTIME_DIR",
    "KVIST_CONFIG_DIR", "KVIST_HUB_IDLE_SECONDS",
];

/// `<private folder>/hub<revision>-<config folder>.sock`: another config folder is another person's life with Kvist.
pub fn socket_path() -> Option<PathBuf> {
    let (config_file, _) = config::config_path_and_boundary().ok()?;
    let digest = Sha256::digest(config_file.as_os_str().as_encoded_bytes());
    let id: String = digest.iter().take(8).map(|byte| format!("{byte:02x}")).collect();
    let folder = match std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from) {
        Some(runtime) if runtime.is_absolute() => runtime.join("kvist"),
        _ => std::env::temp_dir().join(format!("kvist-{}", unsafe { libc::geteuid() })),
    };
    Some(folder.join(format!("hub{REVISION}-{id}.sock")))
}

/// A folder this user made private; anything else could hold a socket somebody else listens on.
pub fn private_folder(folder: &Path) -> bool {
    std::fs::symlink_metadata(folder)
        .is_ok_and(|meta| meta.is_dir() && meta.uid() == unsafe { libc::geteuid() } && meta.permissions().mode() & 0o077 == 0)
}

/// Whether the process at the other end is this user's.
#[cfg(any(target_os = "linux", target_os = "android"))]
pub fn peer_is_this_user(stream: &UnixStream) -> bool {
    let mut credentials: libc::ucred = unsafe { std::mem::zeroed() };
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let result = unsafe {
        libc::getsockopt(stream.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, (&raw mut credentials).cast(), &mut length)
    };
    result == 0 && credentials.uid == unsafe { libc::geteuid() }
}

#[cfg(not(any(target_os = "linux", target_os = "android")))]
pub fn peer_is_this_user(stream: &UnixStream) -> bool {
    let (mut user, mut group) = (0, 0);
    let result = unsafe { libc::getpeereid(stream.as_raw_fd(), &raw mut user, &raw mut group) };
    result == 0 && user == unsafe { libc::geteuid() }
}

/// Starts the hub in a session of its own: closing the terminal that started it does not end it.
fn spawn_hub(socket: &Path) -> io::Result<()> {
    let mut command = Command::new(std::env::current_exe()?);
    command.arg("--hub").arg(socket).env_clear().current_dir("/");
    for name in HUB_ENV {
        if let Some(value) = std::env::var_os(name) {
            command.env(name, value);
        }
    }
    command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    unsafe {
        command.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    // Not waited for: it outlives this window, and init collects it.
    command.spawn().map(drop)
}

/// A connection to the hub, which is started when nobody listens.
fn connect() -> io::Result<UnixStream> {
    let socket = socket_path().ok_or_else(|| io::Error::other("no config folder"))?;
    let deadline = Instant::now() + START_PATIENCE;
    let mut started = false;
    loop {
        if socket.parent().is_some_and(private_folder) {
            match UnixStream::connect(&socket) {
                Ok(stream) if peer_is_this_user(&stream) => return Ok(stream),
                Ok(_) => return Err(io::Error::other("the hub's socket belongs to somebody else")),
                Err(error) if matches!(error.kind(), io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused) => {}
                Err(error) => return Err(error),
            }
        } else if socket.parent().is_some_and(Path::exists) {
            return Err(io::Error::other("the hub's folder is open to others"));
        }
        if !started {
            spawn_hub(&socket)?;
            started = true;
        } else if Instant::now() > deadline {
            return Err(io::Error::new(io::ErrorKind::TimedOut, "the hub did not start"));
        }
        std::thread::sleep(Duration::from_millis(3));
    }
}

/// What a window or a list of agents asks the hub for.
pub struct Asking<'a> {
    pub op: &'a str,
    pub core: &'a [String],
    pub rest: &'a [String],
    pub workspace: &'a str,
    pub session: Option<&'a str>,
    pub history: bool,
}

pub fn ask(asking: &Asking) -> io::Result<UnixStream> {
    let texts = |items: &[String]| Value::Array(items.iter().map(|item| item.as_str().into()).collect());
    // A name or value that is not UTF-8 has no JSON form; a core does not need it.
    let env = std::env::vars_os().filter_map(|(name, value)| Some((name.into_string().ok()?, Value::from(value.into_string().ok()?))));
    let cwd = std::env::current_dir()?;
    let first = Value::Object(object([
        ("op", asking.op.into()),
        ("core", texts(asking.core)),
        ("rest", texts(asking.rest)),
        ("env", Value::Object(Object::from_pairs(env.collect()))),
        ("cwd", cwd.to_string_lossy().as_ref().into()),
        ("workspace", std::path::absolute(config::expand_user(Path::new(asking.workspace)))?.to_string_lossy().as_ref().into()),
        ("session", asking.session.map_or(Value::Null, Value::from)),
        ("history", asking.history.into()),
    ]));
    let mut stream = connect()?;
    writeln!(stream, "{}", first.to_compact())?;
    Ok(stream)
}

/// The core's arguments for another folder than the one they were made for.
pub fn in_workspace(rest: &[String], workspace: &Path) -> Vec<String> {
    let mut rest = rest.to_vec();
    if let Some(at) = rest.iter().position(|argument| argument == "--workspace")
        && let Some(value) = rest.get_mut(at + 1)
    {
        *value = workspace.to_string_lossy().into_owned();
    }
    rest
}
