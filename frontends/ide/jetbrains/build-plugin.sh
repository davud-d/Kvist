#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
PLUGIN_DIR="$SCRIPT_DIR"
# The core is built into the plugin's own directories, never the project's
# dist/ and build/: scripts/installer/install.py runs this next to install_cli.py, and two
# PyInstaller runs writing one dist/kvist interleave into a corrupt archive.
# Kept out of build/ because `gradlew clean` wipes that.
CORE_BUILD_DIR="$PLUGIN_DIR/.build/core"
DIST_DIR="$CORE_BUILD_DIR/dist"
WORK_DIR="$CORE_BUILD_DIR/work"
PLUGIN_BUILD_DIR="$PLUGIN_DIR/build"
SANDBOX_ROOT="$PLUGIN_DIR/.intellijPlatform/sandbox"
PLUGIN_NAME="kvist-intellij"
BINARY_SRC="$DIST_DIR/kvist"
MIN_JAVA_VERSION=17
PREFERRED_JAVA_VERSION=21

log() {
	printf '===> %s\n' "$1"
}

# The binary built here is for this host only; the plugin picks one per platform (see
# KvistBinaryResolver). A Mac gets the folder for its CPU.
case "$(uname -s)/$(uname -m)" in
	Linux/*) BINARY_RELATIVE="bin/linux/kvist.bin" ;;
	Darwin/arm64) BINARY_RELATIVE="bin/mac-arm64/kvist.bin" ;;
	Darwin/*) BINARY_RELATIVE="bin/mac-x64/kvist.bin" ;;
	*)
		printf 'This script builds the Linux and macOS plugin; use build-plugin.ps1 or .bat on Windows.\n' >&2
		exit 1
		;;
esac
BINARY_DST="$PLUGIN_DIR/$BINARY_RELATIVE"

# BSD install, the one macOS ships, has no -D.
install_executable() {
	mkdir -p "$(dirname "$2")"
	install -m 755 "$1" "$2"
}

find_python() {
	local venv_dir
	for venv_dir in "$PROJECT_DIR/.venv" "$PROJECT_DIR/venv"; do
		if [[ -x "$venv_dir/bin/python" ]]; then
			printf '%s\n' "$venv_dir/bin/python"
			return 0
		fi
	done

	if command -v python3 >/dev/null 2>&1; then
		command -v python3
		return 0
	fi

	if command -v python >/dev/null 2>&1; then
		command -v python
		return 0
	fi

	printf 'Python interpreter not found.\n' >&2
	return 1
}

java_major_version() {
	local java_bin="$1/bin/java"
	[[ -x "$java_bin" ]] || return 1
	"$java_bin" -version 2>&1 | sed -n '1s/.*version "\([0-9][0-9]*\).*/\1/p'
}

# Gradle 9 refuses to run on JVM < 17 and the Kotlin toolchain targets 21, so the
# system default JDK (Java 8/11 on many distros) cannot build this plugin.
find_java_home() {
	local candidate version
	local best="" best_version=0

	for candidate in "${JAVA_HOME:-}" /usr/lib/jvm/* /Library/Java/JavaVirtualMachines/*/Contents/Home \
		/opt/homebrew/opt/openjdk*/libexec/openjdk.jdk/Contents/Home /usr/local/opt/openjdk*/libexec/openjdk.jdk/Contents/Home \
		"$(/usr/libexec/java_home 2>/dev/null || true)"; do
		[[ -n "$candidate" && -d "$candidate" ]] || continue
		version="$(java_major_version "$candidate" || true)"
		[[ -n "$version" ]] || continue
		(( version >= MIN_JAVA_VERSION )) || continue

		if (( version == PREFERRED_JAVA_VERSION )); then
			printf '%s\n' "$candidate"
			return 0
		fi

		if (( best_version == 0 || version < best_version )); then
			best="$candidate"
			best_version="$version"
		fi
	done

	if [[ -n "$best" ]]; then
		printf '%s\n' "$best"
		return 0
	fi

	printf 'No JDK %s+ found (needed by Gradle; JAVA_HOME=%s).\n' \
		"$MIN_JAVA_VERSION" "${JAVA_HOME:-unset}" >&2
	return 1
}

stop_running_sandbox_agents() {
	if ! command -v pgrep >/dev/null 2>&1; then
		return 0
	fi

	local pattern="$SANDBOX_ROOT/.*/plugins/$PLUGIN_NAME/${BINARY_RELATIVE//./\\.}"
	local pids
	pids="$(pgrep -f "$pattern" || true)"
	if [[ -z "$pids" ]]; then
		return 0
	fi

	log "Stopping running sandbox Kvist processes"
	while IFS= read -r pid; do
		[[ -n "$pid" ]] || continue
		kill "$pid" 2>/dev/null || true
	done <<< "$pids"

	sleep 1
}

refresh_sandbox_binary() {
	[[ -d "$SANDBOX_ROOT" ]] || return 0

	local copied_any=0
	while IFS= read -r sandbox_bin; do
		[[ -n "$sandbox_bin" ]] || continue
		mkdir -p "$(dirname "$sandbox_bin")"
		install_executable "$BINARY_DST" "$sandbox_bin"
		copied_any=1
		printf '    synced: %s\n' "$sandbox_bin"
	done < <(find "$SANDBOX_ROOT" -type f -path "*/plugins/$PLUGIN_NAME/$BINARY_RELATIVE" 2>/dev/null | sort)

	if [[ "$copied_any" -eq 1 ]]; then
		log "Sandbox binaries refreshed"
	fi
}

PYTHON_BIN="$(find_python)"
JAVA_HOME="$(find_java_home)"
export JAVA_HOME
PATH="$JAVA_HOME/bin:$PATH"
export PATH

log "Project directory: $PROJECT_DIR"
log "Plugin directory: $PLUGIN_DIR"
log "Python: $PYTHON_BIN"
log "Java: $JAVA_HOME (version $(java_major_version "$JAVA_HOME"))"

if [[ ! -f "$PROJECT_DIR/kvist.spec" ]]; then
	printf 'kvist.spec not found in %s\n' "$PROJECT_DIR" >&2
	exit 1
fi

if [[ ! -x "$PLUGIN_DIR/gradlew" ]]; then
	printf 'gradlew not found or not executable in %s\n' "$PLUGIN_DIR" >&2
	exit 1
fi

stop_running_sandbox_agents

log "Cleaning previous Python build artifacts"
rm -rf "$CORE_BUILD_DIR"

log "Cleaning previous plugin build artifacts"
rm -rf "$PLUGIN_BUILD_DIR"

cd "$PROJECT_DIR"
# install.py names the core it has just built, so one run freezes it only once.
if [[ -n "${KVIST_PREBUILT_CORE:-}" ]]; then
	log "Reusing the core already built: $KVIST_PREBUILT_CORE"
	mkdir -p "$DIST_DIR"
	cp "$KVIST_PREBUILT_CORE" "$BINARY_SRC"
else
	log "Building Kvist binary with PyInstaller"
	"$PYTHON_BIN" -m PyInstaller kvist.spec --noconfirm --distpath "$DIST_DIR" --workpath "$WORK_DIR"
fi

if [[ ! -f "$BINARY_SRC" ]]; then
	printf 'PyInstaller output not found: %s\n' "$BINARY_SRC" >&2
	exit 1
fi

log "Installing the host binary into the plugin ($BINARY_RELATIVE)"
install_executable "$BINARY_SRC" "$BINARY_DST"

# The native session program (kernel/session-rs) goes beside the core: the plugin asks it for
# session operations instead of starting the whole frozen core. Optional; the plugin works
# without it, only slower, so a missing Rust is a warning and not a failure.
SESSION_DST="$PLUGIN_DIR/$(dirname "$BINARY_RELATIVE")/kvist-session"
# A copy of an earlier build must not ship next to a core it may not match.
rm -f "$SESSION_DST"
log "Building the native session program"
if command -v cargo >/dev/null 2>&1 && (cd "$PROJECT_DIR/kernel/session-rs" && cargo build --release --locked); then
	install_executable "$PROJECT_DIR/kernel/session-rs/target/release/kvist-session" "$SESSION_DST"
else
	printf 'warning: the native session program was not built; the plugin will serve session operations through the core.\n' >&2
fi

refresh_sandbox_binary

log "Building JetBrains plugin ZIP"
cd "$PLUGIN_DIR"
./gradlew clean buildPlugin

log "Build completed successfully"
printf 'ZIP: %s\n' "$PLUGIN_DIR/build/distributions/"
