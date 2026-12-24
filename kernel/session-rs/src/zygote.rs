//! The gateway's client of the core's fork server (`kernel/zygote.py`, Linux only).
//!
//! Starting the Python core costs the interpreter and its imports before it does any work; the fork
//! server pays them once and forks a copy per start. This program connects to its socket, sends the
//! command line, the whole environment, the working folder and the umask as one JSON line, with the
//! core's stdin, stdout and stderr as `SCM_RIGHTS` descriptors, and reads `{"pid"}`, then (when the
//! core ends) `{"exit"}`. Every failure is `None`: the caller starts the core itself, as before. The
//! socket is looked for where only this person can have put it (a private folder of this user, a
//! socket of this user, a peer of this user), because the environment sent holds their keys.
//!
//! When there is no socket, the next start gets one: a zygote is started detached for the build the
//! command names, and this start goes on without it.

use std::fs::File;
use std::io::{self, BufRead, BufReader};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::fs::{FileTypeExt, MetadataExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use sha2::{Digest, Sha256};

use crate::json::{self, Object, Value};
use crate::start::Start;

/// How long a busy zygote is waited for before the core is started the ordinary way.
const CONNECT_MILLISECONDS: u64 = 200;
/// After the descriptors are sent a fork takes a few milliseconds; a longer silence is a stuck zygote.
const ANSWER_SECONDS: u64 = 1;
/// Environment the zygote itself is started with. It imports with nothing of this person's settings: each
/// core gets the sender's own environment after the fork.
const ZYGOTE_ENV: [&str; 9] = ["PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TMPDIR"];

/// A core started by the zygote: its stdin and stdout pipes, and the connection that says how it ended.
pub struct Remote {
    pub stdin: File,
    pub stdout: File,
    /// Only when it was asked for; else the core writes to this process's stderr.
    pub stderr: Option<File>,
    pub ended: Ended,
}

pub struct Ended(UnixStream);

impl Ended {
    /// The core's exit code, once the zygote says it ended; 1 when the zygote went away without saying.
    pub fn wait(self) -> i32 {
        let mut reader = BufReader::new(self.0);
        let mut line = String::new();
        loop {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) | Err(_) => return 1,
                Ok(_) => {}
            }
            if let Some(code) = json::parse(&line).as_ref().and_then(Value::as_object).and_then(|o| o.get("exit")).and_then(Value::as_int) {
                return i32::try_from(code).unwrap_or(1);
            }
        }
    }
}

/// Whether the zygote is used for this core: always asked for with `KVIST_ZYGOTE=1`, never with `0`,
/// and by default for an unpacked release build (a checkout would keep running the code it imported).
fn enabled(request: &Start) -> bool {
    match request.var("KVIST_ZYGOTE").as_deref() {
        Some("0") => false,
        Some("1") => true,
        _ => Path::new(&request.core[0]).parent().is_some_and(|folder| folder.join("_internal").is_dir()),
    }
}

/// `$KVIST_ZYGOTE_SOCKET`, or `<private folder>/zygote-<build>.sock`. The build is the program (its real path, size
/// and time of change) and, for a checkout, the script after it, so a new build never meets an old zygote.
fn socket_path(request: &Start) -> Option<PathBuf> {
    let core = &request.core;
    if let Some(path) = request.var("KVIST_ZYGOTE_SOCKET") {
        return Some(PathBuf::from(path));
    }
    let program = std::fs::canonicalize(&core[0]).ok()?;
    let meta = std::fs::metadata(&program).ok()?;
    let mut digest = Sha256::new();
    digest.update(program.as_os_str().as_encoded_bytes());
    digest.update(format!(":{}:{}:{:?}", meta.len(), meta.mtime(), meta.mtime_nsec()));
    for argument in &core[1..] {
        digest.update(b"\0");
        digest.update(argument.as_bytes());
    }
    let id: String = digest.finalize().iter().take(8).map(|byte| format!("{byte:02x}")).collect();
    Some(socket_folder().join(format!("zygote-{id}.sock")))
}

fn socket_folder() -> PathBuf {
    match std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from) {
        Some(runtime) if runtime.is_absolute() => runtime.join("kvist"),
        _ => std::env::temp_dir().join(format!("kvist-{}", unsafe { libc::geteuid() })),
    }
}

/// A folder this user made private; anything else could hold a socket somebody else listens on.
fn private_folder(folder: &Path) -> bool {
    std::fs::symlink_metadata(folder)
        .is_ok_and(|meta| meta.is_dir() && meta.uid() == unsafe { libc::geteuid() } && meta.permissions().mode() & 0o077 == 0)
}

fn own_socket(path: &Path) -> bool {
    std::fs::symlink_metadata(path).is_ok_and(|meta| meta.file_type().is_socket() && meta.uid() == unsafe { libc::geteuid() })
}

/// Connects, waiting at most `CONNECT_MILLISECONDS` for a zygote whose queue is full; the error says whether nobody listens.
fn connect(path: &Path) -> io::Result<UnixStream> {
    let deadline = std::time::Instant::now() + Duration::from_millis(CONNECT_MILLISECONDS);
    loop {
        match connect_once(path) {
            Err(error) if error.kind() == io::ErrorKind::WouldBlock && std::time::Instant::now() < deadline => {
                std::thread::sleep(Duration::from_millis(5));
            }
            other => return other,
        }
    }
}

fn connect_once(path: &Path) -> io::Result<UnixStream> {
    let stream = unsafe {
        let fd = libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK, 0);
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        UnixStream::from_raw_fd(fd)
    };
    let mut address: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    address.sun_family = libc::AF_UNIX as libc::sa_family_t;
    let bytes = path.as_os_str().as_encoded_bytes();
    if bytes.len() >= address.sun_path.len() {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "socket path too long"));
    }
    for (slot, byte) in address.sun_path.iter_mut().zip(bytes) {
        *slot = *byte as libc::c_char;
    }
    let length = std::mem::size_of::<libc::sockaddr_un>() as libc::socklen_t;
    let result = unsafe { libc::connect(stream.as_raw_fd(), (&raw const address).cast(), length) };
    if result < 0 {
        let error = io::Error::last_os_error();
        // A full backlog answers EAGAIN at once on a non-blocking socket: busy, not absent.
        if error.raw_os_error() == Some(libc::EAGAIN) {
            return Err(io::Error::new(io::ErrorKind::WouldBlock, "the zygote is busy"));
        }
        return Err(error);
    }
    stream.set_nonblocking(false)?;
    Ok(stream)
}

/// Whether the process at the other end is this user's.
fn peer_is_this_user(stream: &UnixStream) -> bool {
    let mut credentials: libc::ucred = unsafe { std::mem::zeroed() };
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let result = unsafe {
        libc::getsockopt(stream.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, (&raw mut credentials).cast(), &mut length)
    };
    result == 0 && credentials.uid == unsafe { libc::geteuid() }
}

fn pipe() -> io::Result<(OwnedFd, OwnedFd)> {
    let mut ends = [0 as RawFd; 2];
    if unsafe { libc::pipe2(ends.as_mut_ptr(), libc::O_CLOEXEC) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { (OwnedFd::from_raw_fd(ends[0]), OwnedFd::from_raw_fd(ends[1])) })
}

/// `data` through the socket, with `fds` attached to its first byte.
fn send_with_descriptors(stream: &UnixStream, data: &[u8], fds: &[RawFd]) -> io::Result<()> {
    use std::io::Write;

    let payload = std::mem::size_of_val(fds) as u32;
    let space = unsafe { libc::CMSG_SPACE(payload) } as usize;
    // u64 words: a control message header must be aligned to a pointer.
    let mut control = vec![0u64; space.div_ceil(8)];
    let mut vector = libc::iovec { iov_base: data.as_ptr().cast_mut().cast(), iov_len: data.len() };
    let mut message: libc::msghdr = unsafe { std::mem::zeroed() };
    message.msg_iov = &raw mut vector;
    message.msg_iovlen = 1;
    message.msg_control = control.as_mut_ptr().cast();
    message.msg_controllen = space as _;
    let sent = unsafe {
        let header = libc::CMSG_FIRSTHDR(&raw const message);
        (*header).cmsg_level = libc::SOL_SOCKET;
        (*header).cmsg_type = libc::SCM_RIGHTS;
        (*header).cmsg_len = libc::CMSG_LEN(payload) as _;
        std::ptr::copy_nonoverlapping(fds.as_ptr().cast::<u8>(), libc::CMSG_DATA(header), payload as usize);
        libc::sendmsg(stream.as_raw_fd(), &raw const message, libc::MSG_NOSIGNAL)
    };
    if sent < 0 {
        return Err(io::Error::last_os_error());
    }
    // The descriptors went with the first bytes; a long environment may not have gone with them.
    (&*stream).write_all(&data[sent as usize..])
}

/// The one JSON line a start is: the command, the whole environment, the folder and the umask.
fn request_line(request: &Start) -> Option<String> {
    let mut environment = Vec::new();
    match &request.env {
        Some(env) => environment.extend(env.iter().map(|(name, value)| (name.clone(), Value::from(value.as_str())))),
        None => {
            for (name, value) in std::env::vars_os() {
                environment.push((name.into_string().ok()?, Value::from(value.into_string().ok()?)));
            }
        }
    }
    let cwd = match &request.cwd {
        Some(cwd) => cwd.clone(),
        None => std::env::current_dir().ok()?,
    };
    let argv = request.core.iter().chain(&request.rest);
    // This program shows tool calls in the person's words (tool_view.rs); the core leaves it to it.
    environment.retain(|(name, _)| name != "KVIST_TOOL_VIEW");
    environment.push(("KVIST_TOOL_VIEW".to_string(), Value::from("native")));
    let umask = unsafe {
        let old = libc::umask(0o077);
        libc::umask(old);
        old
    };
    let request = Object::from_pairs(vec![
        ("argv".to_string(), Value::from(argv.map(|item| Value::from(item.as_str())).collect::<Vec<_>>())),
        ("env".to_string(), Value::Object(Object::from_pairs(environment))),
        ("cwd".to_string(), Value::from(cwd.to_str()?)),
        ("umask".to_string(), Value::from(u64::from(umask))),
    ]);
    Some(Value::Object(request).to_compact() + "\n")
}

/// The core started from the zygote of this build; `None` when the caller has to start it itself.
pub fn start(request: &Start, capture_errors: bool) -> Option<Remote> {
    if !enabled(request) {
        return None;
    }
    let core = &request.core;
    let path = socket_path(request)?;
    let folder = path.parent()?;
    if !private_folder(folder) {
        // Not there yet: the zygote makes the folder, and the next start finds it. A folder that is
        // there and not ours is left alone.
        if !folder.exists() {
            spawn_zygote(core, &path);
        }
        return None;
    }
    if !own_socket(&path) {
        if !path.exists() {
            spawn_zygote(core, &path);
        }
        return None;
    }
    let stream = match connect(&path) {
        Ok(stream) => stream,
        Err(error) if matches!(error.kind(), io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused) => {
            spawn_zygote(core, &path);
            return None;
        }
        Err(_) => return None,
    };
    if !peer_is_this_user(&stream) {
        return None;
    }
    hand_over(stream, &request_line(request)?, capture_errors)
}

fn hand_over(stream: UnixStream, line: &str, capture_errors: bool) -> Option<Remote> {
    let (stdin_read, stdin_write) = pipe().ok()?;
    let (stdout_read, stdout_write) = pipe().ok()?;
    let (stderr_read, stderr_write) = if capture_errors { pipe().ok().map(|(read, write)| (Some(read), Some(write)))? } else { (None, None) };
    let errors = stderr_write.as_ref().map_or(libc::STDERR_FILENO, AsRawFd::as_raw_fd);
    send_with_descriptors(&stream, line.as_bytes(), &[stdin_read.as_raw_fd(), stdout_write.as_raw_fd(), errors]).ok()?;
    // The core owns these ends now; holding them here would keep its pipes open after it ends.
    drop((stdin_read, stdout_write, stderr_write));
    stream.set_read_timeout(Some(Duration::from_secs(ANSWER_SECONDS))).ok()?;
    let mut answer = String::new();
    BufReader::new(&stream).read_line(&mut answer).ok()?;
    let answer = json::parse(&answer)?;
    answer.as_object()?.get("pid")?.as_int()?;
    stream.set_read_timeout(None).ok()?;
    Some(Remote { stdin: File::from(stdin_write), stdout: File::from(stdout_read), stderr: stderr_read.map(File::from), ended: Ended(stream) })
}

/// Starts the zygote of this build, detached, for the next start to find; this start does not wait for it.
fn spawn_zygote(core: &[String], socket: &Path) {
    let mut command = Command::new(&core[0]);
    command.args(&core[1..]).arg("--zygote").arg(socket).env_clear();
    for name in ZYGOTE_ENV {
        if let Some(value) = std::env::var_os(name) {
            command.env(name, value);
        }
    }
    if let Some(runtime) = std::env::var_os("XDG_RUNTIME_DIR") {
        command.env("XDG_RUNTIME_DIR", runtime);
    }
    command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    // Its own session: closing the terminal that started this one does not end it.
    unsafe {
        command.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    if let Err(error) = command.spawn() {
        eprintln!("kvist gateway: cannot start the core's fork server: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plain(core: &[&str]) -> Start {
        Start { core: core.iter().map(|item| item.to_string()).collect(), rest: Vec::new(), env: None, cwd: None }
    }

    #[test]
    fn the_socket_name_follows_the_program() {
        let args = |program: &str, script: &str| plain(&[program, script]);
        let one = socket_path(&args("/bin/sh", "a.py")).unwrap();
        let other_script = socket_path(&args("/bin/sh", "b.py")).unwrap();
        let other_program = socket_path(&args("/bin/cat", "a.py")).unwrap();
        assert_ne!(one, other_script);
        assert_ne!(one, other_program);
        assert_eq!(one, socket_path(&args("/bin/sh", "a.py")).unwrap());
    }

    #[test]
    fn a_missing_program_has_no_socket() {
        assert!(socket_path(&plain(&["/nonexistent-kvist-core"])).is_none());
    }

    #[test]
    fn descriptors_travel_with_the_line() {
        let (mut left, right) = UnixStream::pair().unwrap();
        let (read_end, write_end) = pipe().unwrap();
        send_with_descriptors(&left, b"hello\n", &[write_end.as_raw_fd()]).unwrap();
        drop(write_end);
        // Receive on the other side and write through the passed descriptor.
        let mut data = [0u8; 16];
        let mut control = [0u64; 8];
        let mut vector = libc::iovec { iov_base: data.as_mut_ptr().cast(), iov_len: data.len() };
        let mut message: libc::msghdr = unsafe { std::mem::zeroed() };
        message.msg_iov = &raw mut vector;
        message.msg_iovlen = 1;
        message.msg_control = control.as_mut_ptr().cast();
        message.msg_controllen = std::mem::size_of_val(&control) as _;
        let received = unsafe { libc::recvmsg(right.as_raw_fd(), &raw mut message, 0) };
        assert_eq!(&data[..received as usize], b"hello\n");
        let fd = unsafe { *(libc::CMSG_DATA(libc::CMSG_FIRSTHDR(&raw const message)) as *const RawFd) };
        let mut passed = unsafe { File::from_raw_fd(fd) };
        io::Write::write_all(&mut passed, b"x").unwrap();
        drop(passed);
        let mut got = String::new();
        io::Read::read_to_string(&mut File::from(read_end), &mut got).unwrap();
        assert_eq!(got, "x");
        let _ = &mut left;
    }

    #[test]
    fn nothing_listening_is_not_found() {
        let error = connect(Path::new("/nonexistent-kvist-zygote.sock")).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::NotFound);
    }

    #[test]
    fn a_checkout_core_is_off_unless_asked_for() {
        // Without KVIST_ZYGOTE a plain program (no `_internal` folder beside it) is not served from a zygote.
        if std::env::var_os("KVIST_ZYGOTE").is_none() {
            assert!(!enabled(&plain(&["/bin/sh"])));
        }
    }
}
