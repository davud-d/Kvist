//! `--open-space`: a plain `kvist` opens Space without starting Python first.
//!
//! This is `kernel/launcher.py::open_space_directly` in Rust. The frozen Python core needs about
//! 0.3 s just to start and import what it needs to answer "is this a plain launch?", and Space
//! needs none of that to draw its screen. The installed `kvist` wrapper runs
//! `kvist-session --open-space --core <kvist-core> -- <the arguments kvist got>` first:
//!
//! * not a plain launch (another interface, extra flags, no provider, a main machine, ...):
//!   exit code 3 and nothing printed, and the wrapper starts the Python core as before;
//! * a plain launch: Space runs as a child, with the environment `launcher.frontend_environment`
//!   gives it, and this program exits with Space's status. When the person picks another
//!   interface in Space (exit code 64), the Python core is started in this process's place and
//!   told by `KVIST_PENDING_SWITCH` which file Space left.
//!
//! The decision reads the same files in the same order as the Python one, and any unreadable
//! file means "not plain" there too; `kernel/tests/test_launch_native.py` runs both on the same
//! inputs through `--dry-run`, which prints the decision and starts nothing.

use std::fs::{self, File};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::config::config_path_and_boundary;
use crate::durable;
use crate::json::{Object, Value};
use crate::user_config;
use crate::{SERVED_BY_PYTHON, pytext};

/// What an interface exits with for "/tui": the person chose another one (`SWITCH_CODE`).
const SWITCH_CODE: i32 = 64;
const SWITCH_FILE_ENV: &str = "KVIST_SWITCH_FILE";
/// Names the switch file for the Python core started after Space asked for another interface.
const PENDING_SWITCH_ENV: &str = "KVIST_PENDING_SWITCH";
const CORE_CMD_ENV: &str = "KVIST_CORE_CMD";
const SESSION_CMD_ENV: &str = "KVIST_SESSION_CMD";
const SESSION_BIN_ENV: &str = "KVIST_SESSION_BIN";
const TRAY_HOST_ENV: &str = "KVIST_TRAY_HOST";
const SPACE_ENV: &str = "KVIST_SPACE";
const SCRATCH_PREFIX: &str = "kvist-switch-";
/// The status bar module is added once the first second, when the core and Space are starting, is over.
const TRAY_DELAY: Duration = Duration::from_millis(2500);
const TRAY_NICE: i32 = 10;

/// What `kvist` was told, as `launcher._plain_request` reads it.
#[derive(Debug, Default, PartialEq)]
struct Given {
    workspace: Option<String>,
    frontend: Option<String>,
    local: bool,
}

/// `--open-space [--dry-run] --core <program> [--] <arguments of kvist>`.
#[derive(Debug, PartialEq)]
struct Options {
    core: PathBuf,
    dry_run: bool,
    passed: Vec<String>,
}

fn parse_options(arguments: &[String]) -> Option<Options> {
    let mut core = None;
    let mut dry_run = false;
    let mut arguments = arguments.iter();
    while let Some(argument) = arguments.next() {
        match argument.as_str() {
            "--dry-run" => dry_run = true,
            "--core" => core = Some(PathBuf::from(arguments.next()?)),
            "--" => return Some(Options { core: core?, dry_run, passed: arguments.cloned().collect() }),
            _ => return None,
        }
    }
    Some(Options { core: core?, dry_run, passed: Vec::new() })
}

/// `launcher._plain_request`: the options of a plain launch, or None for anything else.
/// A value is never a flag, and a repeated `--workspace` is won by the last one.
fn plain_request(arguments: &[String]) -> Option<Given> {
    let mut given = Given::default();
    let mut rest = arguments.iter();
    while let Some(flag) = rest.next() {
        if flag == "--local" {
            given.local = true;
            continue;
        }
        if flag != "--workspace" && flag != "--frontend" {
            return None;
        }
        let value = rest.next().filter(|value| !value.starts_with('-'))?;
        if flag == "--workspace" {
            given.workspace = Some(value.clone());
        } else {
            given.frontend = Some(value.clone());
        }
    }
    Some(given)
}

/// `launcher._opens_space`: whether `kernel.main` would start Space right away for this request.
/// Every unreadable file answers "no", as the `except` there does.
fn opens_space(given: &Given) -> bool {
    if given.frontend.as_deref().unwrap_or("space") != "space" {
        return false;
    }
    if given.frontend.is_none() && saved_text("frontend").as_deref() != Some("space") {
        return false;
    }
    // Without a provider the first-run screen opens.
    let from_environment = std::env::var_os("AGENT_LLM_PROVIDER").is_some_and(|value| !value.is_empty());
    if !from_environment && saved_provider().is_none() {
        return false;
    }
    // With a main machine the work is on that server.
    given.local || main_machine_is_absent()
}

/// A string value of `config.json`, as `get_saved_frontend` reads it; None when the file cannot be read.
fn saved_text(key: &str) -> Option<String> {
    let config = user_config::load().ok()?;
    config.get(key).and_then(Value::as_str).map(str::to_string)
}

/// `get_saved_provider_or_none`: a non-empty saved provider.
fn saved_provider() -> Option<String> {
    let config = user_config::load().ok()?;
    user_config::stripped_text(config.get(user_config::LLM_PROVIDER_KEY))
}

/// `ssh.machines.main_machine() is None`, false when `machines.json` cannot be read.
fn main_machine_is_absent() -> bool {
    let Ok((config_path, _)) = config_path_and_boundary() else { return false };
    let path = config_path.with_file_name("machines.json");
    if !path.exists() {
        return true;
    }
    let Some(folder) = path.parent() else { return false };
    let Ok(boundary) = durable::canonical(folder) else { return false };
    let Ok(machines) = durable::read_json_object(&path, &boundary, true) else { return false };
    let Some(name) = machines.get("default").and_then(Value::as_str) else { return true };
    let known = machines.get("machines").and_then(Value::as_object).and_then(|all| all.get(name)).and_then(Value::as_object);
    // `_machine_from`: a machine is one with a host.
    let host = known.and_then(|machine| machine.get("host")).and_then(Value::as_str);
    host.is_none_or(|host| pytext::strip(host).is_empty())
}

/// `os.path.expanduser` for `~` and `~/...`; None for `~user`, which needs the account database
/// and is left to Python.
fn expand_workspace(raw: &str) -> Option<PathBuf> {
    if raw != "~" && !raw.starts_with("~/") {
        return if raw.starts_with('~') { None } else { Some(PathBuf::from(raw)) };
    }
    Some(crate::config::expand_user(Path::new(raw)))
}

fn is_executable_file(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    let Ok(c_path) = std::ffi::CString::new(path.as_os_str().as_bytes()) else { return false };
    path.is_file() && unsafe { libc::access(c_path.as_ptr(), libc::X_OK) } == 0
}

/// `host_programs.host_program`: the first executable file of that name on PATH that is not in the
/// workspace, which sandboxed commands can write. A workspace holding the home folder is not filtered.
fn which(name: &str, workspace: &Path) -> Option<PathBuf> {
    let search = std::env::var_os("PATH").unwrap_or_else(|| "/bin:/usr/bin".into());
    let home = crate::sys::account_home().map(|home| fs::canonicalize(&home).unwrap_or(home));
    let open = home.is_some_and(|home| home.starts_with(workspace));
    let outside = |path: &Path| open || !fs::canonicalize(path).is_ok_and(|real| real.starts_with(workspace));
    std::env::split_paths(&search)
        .filter(|folder| open || (folder.is_absolute() && !folder.starts_with(workspace) && outside(folder)))
        .map(|folder| folder.join(name))
        .find(|candidate| is_executable_file(candidate) && outside(candidate))
}

/// `launcher.find_space`: `KVIST_SPACE`, then `kvist-space` on PATH, then the build inside the core's files.
fn find_space(app_root: &Path, workspace: &Path) -> Option<PathBuf> {
    let explicit = std::env::var_os(SPACE_ENV).filter(|value| !value.is_empty()).map(PathBuf::from);
    let build = app_root.join("frontends/tui/space/target/release/kvist-space");
    [explicit, which("kvist-space", workspace), Some(build)].into_iter().flatten().find(|candidate| is_executable_file(candidate))
}

/// `native.find_session_binary`: `KVIST_SESSION_BIN` alone when set, else PATH, else the core's own build.
fn find_session_binary(app_root: &Path, workspace: &Path) -> Option<PathBuf> {
    if let Some(explicit) = std::env::var_os(SESSION_BIN_ENV).filter(|value| !value.is_empty()) {
        let explicit = PathBuf::from(explicit);
        return is_executable_file(&explicit).then_some(explicit);
    }
    let build = app_root.join("kernel/session-rs/target/release/kvist-session");
    [which("kvist-session", workspace), Some(build)].into_iter().flatten().find(|candidate| is_executable_file(candidate))
}

fn path_list(items: &[&Path]) -> Value {
    Value::from(items.iter().map(|item| Value::from(item.to_string_lossy().into_owned())).collect::<Vec<_>>())
}

/// `json.dumps` of a list of paths.
fn json_list(items: &[&Path]) -> String {
    path_list(items).to_compact()
}

/// What Space runs as its core: the core behind the gateway when the session program is there
/// (`launcher.gateway_core_command`).
fn space_core_command(plan: &Plan) -> Value {
    let Some(session) = &plan.session else { return path_list(&[&plan.core]) };
    Value::from(vec![
        Value::from(session.to_string_lossy().into_owned()),
        Value::from("--gateway"),
        Value::from("--core-cmd"),
        Value::from(json_list(&[&plan.core])),
    ])
}

/// Everything a plain launch needs, found out before anything is started.
struct Plan {
    core: PathBuf,
    workspace: PathBuf,
    space: PathBuf,
    session: Option<PathBuf>,
}

/// None when this is not a plain launch (or one this program does not serve) and Python has to go on.
fn decide(options: &Options) -> Option<Plan> {
    let given = plain_request(&options.passed)?;
    if !opens_space(&given) {
        return None;
    }
    let workspace = expand_workspace(given.workspace.as_deref().unwrap_or(""))?;
    // Without a folder, or with one that is not there yet, kernel.main picks or creates it.
    if workspace.as_os_str().is_empty() || !workspace.is_dir() {
        return None;
    }
    let workspace = fs::canonicalize(workspace).ok()?;
    // The core of this installation is the program inside the unpacked build, named by its real path.
    let core = fs::canonicalize(&options.core).ok()?;
    let app_root = core.parent()?.join("_internal");
    if !app_root.is_dir() {
        return None;
    }
    let space = find_space(&app_root, &workspace)?;
    let session = find_session_binary(&app_root, &workspace);
    Some(Plan { core, workspace, space, session })
}

fn dry_run_report(plan: Option<&Plan>) -> Object {
    let Some(plan) = plan else {
        return Object::from_pairs(vec![("open".to_string(), Value::Bool(false))]);
    };
    let text = |path: &Path| Value::from(path.to_string_lossy().into_owned());
    let session = plan.session.as_deref().map_or(Value::Null, |binary| path_list(&[binary]));
    Object::from_pairs(vec![
        ("open".to_string(), Value::Bool(true)),
        ("workspace".to_string(), text(&plan.workspace)),
        ("program".to_string(), text(&plan.space)),
        ("core_cmd".to_string(), space_core_command(plan)),
        ("session_cmd".to_string(), session),
    ])
}

/// `tempfile.mkdtemp(prefix="kvist-switch-")`: a private folder for the file Space leaves when the person picks another interface.
fn make_scratch() -> Option<PathBuf> {
    let base = ["TMPDIR", "TEMP", "TMP"]
        .iter()
        .filter_map(std::env::var_os)
        .find(|value| !value.is_empty())
        .map_or_else(|| PathBuf::from("/tmp"), PathBuf::from);
    const LETTERS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
    for _ in 0..100 {
        let mut random = [0u8; 8];
        getrandom::getrandom(&mut random).ok()?;
        let suffix: String = random.iter().map(|byte| LETTERS[usize::from(*byte) % LETTERS.len()] as char).collect();
        let path = base.join(format!("{SCRATCH_PREFIX}{suffix}"));
        match fs::DirBuilder::new().mode(0o700).create(&path) {
            Ok(()) => return Some(path),
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(_) => return None,
        }
    }
    None
}

static INTERRUPTED: AtomicBool = AtomicBool::new(false);

extern "C" fn note_interrupt(_signal: libc::c_int) {
    INTERRUPTED.store(true, Ordering::SeqCst);
}

/// Ctrl+C reaches this program only while the terminal is cooked: Space reads keys itself.
/// The handler has no SA_RESTART, so it ends the wait for Space.
fn catch_interrupt() {
    // SAFETY: the handler only stores into an atomic.
    unsafe {
        let mut action: libc::sigaction = std::mem::zeroed();
        action.sa_sigaction = note_interrupt as extern "C" fn(libc::c_int) as usize;
        libc::sigemptyset(&mut action.sa_mask);
        libc::sigaction(libc::SIGINT, &action, std::ptr::null_mut());
    }
}

enum Ended {
    Code(i32),
    Interrupted,
}

/// Wait for `pid`; on Ctrl+C kill it and say so (Python's `KeyboardInterrupt` branch).
fn wait_for(pid: libc::pid_t) -> Ended {
    let mut status: libc::c_int = 0;
    loop {
        // SAFETY: plain waitpid on a child this process started.
        let found = unsafe { libc::waitpid(pid, &mut status, 0) };
        if found == pid {
            break;
        }
        let interrupted = found < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EINTR);
        if !(interrupted || INTERRUPTED.load(Ordering::SeqCst)) {
            return Ended::Code(1);
        }
        if INTERRUPTED.load(Ordering::SeqCst) {
            // SAFETY: signalling and reaping the same child.
            unsafe {
                libc::kill(pid, libc::SIGKILL);
                libc::waitpid(pid, &mut status, 0);
            }
            return Ended::Interrupted;
        }
    }
    Ended::Code(exit_code(std::process::ExitStatus::from_raw(status)))
}

/// What Python's `process.wait()` makes of a status: a signal is a negative number, which `SystemExit` turns into `256 - n`.
fn exit_code(status: std::process::ExitStatus) -> i32 {
    match (status.code(), status.signal()) {
        (Some(code), _) => code,
        (None, Some(signal)) => 256 - signal,
        (None, None) => 1,
    }
}

/// Add the status bar module through the core, detached, at low priority and after Space is up;
/// what it says when it fails is kept for after Space is gone.
fn install_tray_module_later(core: PathBuf, failure: Arc<Mutex<Option<String>>>) {
    std::thread::spawn(move || {
        std::thread::sleep(TRAY_DELAY);
        let mut command = Command::new(core);
        command.args(["--tray-op", "install-bar"]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped());
        command.process_group(0);
        // SAFETY: setpriority is async-signal-safe.
        unsafe {
            command.pre_exec(|| {
                libc::setpriority(libc::PRIO_PROCESS, 0, TRAY_NICE);
                Ok(())
            });
        }
        let Ok(child) = command.spawn() else { return };
        let Ok(done) = child.wait_with_output() else { return };
        if done.status.code() == Some(1) {
            let text = String::from_utf8_lossy(&done.stderr).trim().to_string();
            if !text.is_empty() {
                *failure.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(text);
            }
        }
    });
}

pub fn run(arguments: &[String]) -> ExitCode {
    let Some(options) = parse_options(arguments) else { return ExitCode::from(SERVED_BY_PYTHON) };
    let plan = if options.dry_run || (is_terminal(0) && is_terminal(1)) { decide(&options) } else { None };
    if options.dry_run {
        println!("{}", Value::Object(dry_run_report(plan.as_ref())).to_compact());
        return ExitCode::SUCCESS;
    }
    match plan.and_then(|plan| open_space(plan, &options)) {
        Some(code) => code,
        None => ExitCode::from(SERVED_BY_PYTHON),
    }
}

fn is_terminal(descriptor: libc::c_int) -> bool {
    // SAFETY: isatty only inspects the descriptor.
    unsafe { libc::isatty(descriptor) == 1 }
}

/// Run Space; None when it could not be started and Python has to go on.
fn open_space(plan: Plan, options: &Options) -> Option<ExitCode> {
    // The shared lock on the unpacked build's program, held until this process ends: an update
    // removes older `unpacked-*` folders but skips one whose program is locked (`_hold_unpacked_build`).
    let lock = File::open(&plan.core).ok()?;
    lock.lock_shared().ok()?;
    let scratch = make_scratch()?;
    let switch_file = scratch.join("frontend");
    catch_interrupt();
    let mut command = Command::new(&plan.space);
    command.arg("--workspace").arg(&plan.workspace);
    command.env(TRAY_HOST_ENV, "1");
    command.env(CORE_CMD_ENV, space_core_command(&plan).to_compact());
    command.env(SWITCH_FILE_ENV, &switch_file);
    command.env_remove(SESSION_CMD_ENV);
    if let Some(session) = &plan.session {
        command.env(SESSION_CMD_ENV, json_list(&[session]));
    }
    let Ok(child) = command.spawn() else {
        let _ = fs::remove_dir_all(&scratch);
        return None;
    };
    let failure = Arc::new(Mutex::new(None));
    install_tray_module_later(plan.core.clone(), Arc::clone(&failure));
    let ended = wait_for(child.id() as libc::pid_t);
    let Ended::Code(code) = ended else {
        let _ = fs::remove_dir_all(&scratch);
        return Some(ExitCode::from(130));
    };
    if let Some(text) = failure.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).take() {
        eprintln!("Could not add the Kvist icon to the status bar: {text}");
    }
    if code == SWITCH_CODE {
        // The core applies the switch and removes the folder (`kernel.main`, via `take_pending_switch`).
        let mut core = Command::new(&plan.core);
        core.args(&options.passed).env(TRAY_HOST_ENV, "1").env(PENDING_SWITCH_ENV, &switch_file);
        let error = core.exec();
        eprintln!("Could not start {}: {error}", plan.core.display());
        let _ = fs::remove_dir_all(&scratch);
        return Some(ExitCode::from(1));
    }
    let _ = fs::remove_dir_all(&scratch);
    // A negative status reaches the shell as its low byte, as `SystemExit(-9)` does.
    Some(ExitCode::from((code & 0xff) as u8))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    fn words(items: &[&str]) -> Vec<String> {
        items.iter().map(|item| item.to_string()).collect()
    }

    #[test]
    fn options_name_the_core_and_pass_the_rest_on() {
        let parsed = parse_options(&words(&["--core", "/a/kvist-core", "--", "--workspace", "/w", "--local"])).unwrap();
        assert_eq!(parsed, Options { core: "/a/kvist-core".into(), dry_run: false, passed: words(&["--workspace", "/w", "--local"]) });
        let dry = parse_options(&words(&["--dry-run", "--core", "c"])).unwrap();
        assert!(dry.dry_run && dry.passed.is_empty());
    }

    #[test]
    fn options_without_a_core_or_with_strangers_are_refused() {
        assert_eq!(parse_options(&words(&["--", "--workspace", "/w"])), None);
        assert_eq!(parse_options(&words(&["--core"])), None);
        assert_eq!(parse_options(&words(&["--core", "c", "--other"])), None);
    }

    #[test]
    fn a_plain_request_is_workspace_frontend_and_local_only() {
        let given = plain_request(&words(&["--workspace", "/w", "--frontend", "space", "--local"])).unwrap();
        assert_eq!(given, Given { workspace: Some("/w".into()), frontend: Some("space".into()), local: true });
        assert_eq!(plain_request(&[]), Some(Given::default()));
    }

    #[test]
    fn the_last_workspace_wins() {
        let given = plain_request(&words(&["--workspace", "/pwd", "--workspace", "/chosen"])).unwrap();
        assert_eq!(given.workspace.as_deref(), Some("/chosen"));
    }

    #[test]
    fn anything_else_is_not_plain() {
        for other in [
            &["--doctor"][..],
            &["--workspace"],
            &["--workspace", "--local"],
            &["--workspace=/w"],
            &["--frontend", "-x"],
            &["--workspace", "/w", "extra"],
            &["--local=1"],
        ] {
            assert_eq!(plain_request(&words(other)), None, "{other:?}");
        }
    }

    #[test]
    fn an_empty_value_is_still_a_value() {
        let given = plain_request(&words(&["--workspace", ""])).unwrap();
        assert_eq!(given.workspace.as_deref(), Some(""));
    }

    #[test]
    fn only_tilde_and_tilde_slash_are_expanded_here() {
        assert_eq!(expand_workspace("/abs"), Some(PathBuf::from("/abs")));
        assert_eq!(expand_workspace("rel/x"), Some(PathBuf::from("rel/x")));
        assert_eq!(expand_workspace("~someone/x"), None);
        assert!(expand_workspace("~/x").is_some_and(|path| path.ends_with("x") && path.is_absolute()));
    }

    #[test]
    fn a_core_command_is_a_json_list() {
        assert_eq!(json_list(&[Path::new("/a b/kvist-core")]), "[\"/a b/kvist-core\"]");
    }

    #[test]
    fn a_signal_is_a_negative_status_like_in_python() {
        assert_eq!(exit_code(std::process::ExitStatus::from_raw(9)), 247);
        assert_eq!(exit_code(std::process::ExitStatus::from_raw(3 << 8)), 3);
    }

    #[test]
    fn a_scratch_folder_is_private_and_named_like_the_switch_folders() {
        let folder = make_scratch().unwrap();
        let mode = fs::metadata(&folder).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o700);
        assert!(folder.file_name().unwrap().to_string_lossy().starts_with(SCRATCH_PREFIX));
        fs::remove_dir(&folder).unwrap();
    }
}
