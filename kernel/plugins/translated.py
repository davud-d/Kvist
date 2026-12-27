# -*- coding: utf-8 -*-
"""Skills and MCP servers of Claude Code, Codex and OpenCode, installed into Kvist (docs/TRANSLATE.md).

The translation itself is native (``kernel/session-rs/src/translate``); there is no Python twin. This
module puts its results where Kvist keeps its own: a skill goes through ``SkillRegistry`` like any
other package, a server into ``mcp.json``. A person translates once (``--skill-op install``,
``--mcp-op add``) or follows an agent (``--agents-op follow``): then every running Kvist holds a watcher
and what changes there changes here a moment later.

``translated.json`` remembers what came from where, so that following never touches what the person
made in Kvist, and what they removed here does not come back.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from kernel.plugins.grants import GrantStore
from kernel.plugins.manifest import MANIFEST_NAME, ManifestError
from kernel.plugins.mcp import McpError, load_definitions, remove_server, save_server
from kernel.plugins.paths import config_dir, plugins_root, skills_root
from kernel.plugins.registry import ACTIVE_FILE, RegistryError, SkillRegistry
from kernel.session.durable_json import JsonStorageError, exclusive_storage_lock, read_json_object, write_json_object
from kernel.session.native import bundled_session_binary, find_session_binary

AGENTS = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode"}
ORIGIN = "translated"
# A followed skill makes a version per edit; older tasks may still read the last few.
KEPT_VERSIONS = 3
_RUN_TIMEOUT = 60
_MAX_ID = 32
# What the person may have set in Kvist for a translated server; the other agent has no such settings.
_KVIST_SERVER_KEYS = ("sandbox", "network", "workspace", "readonly_tools", "confirm_tools")
_FOREIGN_SERVER_KEYS = frozenset({"mcpServers", "mcp_servers", "servers", "mcp", "args", "type", "environment", "env_vars",
                                  "http_headers", "env_http_headers", "bearer_token_env_var"})

# A desktop app has no console, and Windows would open one for each program.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_log = logging.getLogger(__name__)
# Raised after every change a watcher made, so that running agents read the catalog again.
_revision = 0
# The watcher of this process and whom it follows.
_watcher: subprocess.Popen[bytes] | None = None
_watched: list[str] = []
_TYPED = re.compile(r"^/(?P<name>[\w-]+)(?:\s+(?P<request>.*))?$", re.DOTALL)


class TranslateError(RuntimeError):
    """Something of another agent that could not be translated, with the reason."""


def revision() -> int:
    return _revision


def _program() -> str:
    # The program that came with this core first: one on PATH may be older and not know --translate.
    program = bundled_session_binary() or find_session_binary()
    if program is None:
        raise TranslateError("translating needs the native program kvist-session; build it with "
                             "`cargo build --release` in kernel/session-rs")
    return program


def _ask(*arguments: str, stdin: str = "") -> dict[str, Any]:
    try:
        done = subprocess.run([_program(), "--translate", *arguments], input=stdin.encode("utf-8"),
                              capture_output=True, timeout=_RUN_TIMEOUT, creationflags=_NO_WINDOW)
        answer = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise TranslateError(f"kvist-session did not translate: {error}") from None
    if not answer.get("ok"):
        raise TranslateError(str(answer.get("error") or "unknown error"))
    return answer


# --- what was translated ----------------------------------------------------


def _state_path() -> Path:
    return plugins_root() / "translated.json"


def _read_state() -> dict[str, Any]:
    path = _state_path()
    state = read_json_object(path, boundary=config_dir(), empty_as_missing=True) if path.is_file() else {}
    for key in ("skills", "servers"):
        state.setdefault(key, {})
    for key in ("following", "declined"):
        state.setdefault(key, [])
    return state


def _locked():
    """One change at a time over all windows: each has its own watcher and sees the same edit."""
    plugins_root().mkdir(parents=True, exist_ok=True, mode=0o700)
    return exclusive_storage_lock(plugins_root() / "translated.lock", boundary=config_dir())


def _write_state(state: dict[str, Any]) -> None:
    write_json_object(_state_path(), state, boundary=config_dir())


# --- once, at the person's word ---------------------------------------------


def is_foreign_skill(path: str) -> bool:
    if path.partition(":")[0] in AGENTS:
        return True
    source = Path(path)
    if source.is_file():
        return source.suffix == ".md"
    return source.is_dir() and not (source / MANIFEST_NAME).is_file() and bool(_skill_sources(source))


def _is_skill(folder: Path) -> bool:
    return folder.is_dir() and any(item.name.lower() == "skill.md" for item in folder.iterdir())


def _skill_sources(folder: Path) -> list[Path]:
    """The skill itself, or those of a folder of skills or of a plugin (its ``skills`` folder)."""
    if _is_skill(folder):
        return [folder]
    root = folder / "skills" if (folder / "skills").is_dir() else folder
    return [item for item in sorted(root.iterdir()) if not item.name.startswith(".") and _is_skill(item)]


def install_skills(registry: SkillRegistry, path: str) -> list[dict[str, Any]]:
    """Translate and install ``path``: a skill, a command file, a folder of skills, or ``claude:<name>``."""
    agent, _, wanted = path.partition(":")
    if agent in AGENTS:
        rows = _ask("scan", "--from", agent)["skills"]
        rows = [row for row in rows if wanted in (row["id"], row["name"], Path(row["source"]).stem)]
        if not rows:
            raise TranslateError(f"{AGENTS[agent]} has no skill {wanted!r}; see kvist --agents-op list")
        sources = [(row["agent"], Path(row["source"])) for row in rows[:1]]
    else:
        source = Path(path).absolute()
        sources = [(None, item) for item in ([source] if source.is_file() else _skill_sources(source))]
    with _locked():
        state = _read_state()
        try:
            return [_install(registry, state, source, agent) for agent, source in sources]
        finally:
            _write_state(state)


def _install(registry: SkillRegistry, state: dict[str, Any], source: Path, agent: str | None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="kvist-translate-") as folder:
        package = Path(folder) / "package"
        choice = ["--agent", agent] if agent else []
        row = _ask("skill", "--source", str(source), "--out", str(package), *choice)["skill"]
        key = _key(row)
        known = state["skills"].get(key, {}).get("id")
        skill_id = known if known and registry.active_version(known) else _free_id(registry, row)
        if skill_id != row["id"]:
            shutil.rmtree(package)
            _ask("skill", "--source", str(source), "--out", str(package), "--agent", row["agent"], "--id", skill_id)
        result = registry.install(package, origin=ORIGIN)
    registry.activate(result.skill_id, result.version, result.digest)
    _forget_old_versions(registry, skill_id)
    state["skills"][key] = {"id": skill_id, "version": row["version"], "content": row["content"],
                            "summary": row["summary"]}
    if key in state["declined"]:
        state["declined"].remove(key)
    return {"id": skill_id, "name": row["name"], "from": AGENTS[row["agent"]], "version": row["version"],
            "created": result.created, "source": row["source"], "warnings": row["warnings"]}


# --- as a slash command -----------------------------------------------------


def command_name(skill_id: str) -> str:
    return skill_id.replace("_", "-")


def commands(taken: frozenset[str] | set[str]) -> dict[str, tuple[str, str]]:
    """``/name`` -> (skill id, summary) of every translated skill, as it is called in the agent it came from.

    ``taken`` names win. Read from one small file: the manifest is built at every start.
    """
    try:
        known = _read_state()["skills"].values()
    except JsonStorageError as error:
        _log.warning("translated.json cannot be read: %s", error)
        return {}
    return {command_name(item["id"]): (item["id"], item.get("summary", "")) for item in known
            if command_name(item["id"]) not in taken and (skills_root() / item["id"] / ACTIVE_FILE).is_file()}


def expand_command(goal: str, taken: Callable[[], set[str]]) -> tuple[str, str] | None:
    """For a typed ``/name request`` of a translated skill: the goal for the model and the request; else None."""
    match = _TYPED.match(goal.strip())
    if match is None:
        return None
    name = command_name(match["name"].casefold())
    found = commands(taken()).get(name)
    if found is None:
        return None
    request = (match["request"] or "").strip()
    attach = json.dumps({"op": "attach", "skill": found[0]})
    return (f"{request or f'/{name}'}\n\nThe person started this with /{name}, the command of the installed skill {found[0]}: call skills {attach} "
            f"first and follow the skill for this request. Its $ARGUMENTS are: {request or '(nothing was typed)'}"), request


def _key(row: dict[str, Any]) -> str:
    return f"{row['agent']}:{row['source']}"


def _free_id(registry: SkillRegistry, row: dict[str, Any]) -> str:
    """The skill's own id, or with the agent's name after it when Kvist has another skill of that id."""
    from kernel.plugins.bundled import bundled_sources

    taken = {source.name for source in bundled_sources()}
    suffix = f"_{row['agent']}"
    candidates = [row["id"], *(f"{suffix}{number}" for number in ("", *(f"_{n}" for n in range(2, 100))))]
    for index, candidate in enumerate(candidates):
        skill_id = candidate if index == 0 else row["id"][:_MAX_ID - len(candidate)].rstrip("_") + candidate
        if skill_id not in taken and not registry.versions(skill_id):
            return skill_id
    raise TranslateError(f"no free id for the skill {row['id']}")


def _forget_old_versions(registry: SkillRegistry, skill_id: str) -> None:
    versions = {version: info for version, info in registry.versions(skill_id).items() if info.get("origin") == ORIGIN}
    newest_first = sorted(versions, key=lambda version: versions[version].get("installed_at", 0), reverse=True)
    for version in newest_first[KEPT_VERSIONS:]:
        if version != registry.active_version(skill_id):
            registry.remove_version(skill_id, version)


def is_foreign_server(payload: dict[str, Any]) -> bool:
    return bool(_FOREIGN_SERVER_KEYS & set(payload)) or isinstance(payload.get("command"), str) or (
        "url" in payload and "inherit_env" not in payload)


def translate_servers(name: str | None, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """``name``, ``definition`` and ``warnings`` of each server in a definition another agent would read."""
    return _ask("server", *(["--name", name] if name else []), stdin=json.dumps(payload))["servers"]


def put_server(name: str, definition: dict[str, Any]) -> None:
    """Save a server; when it is now another one, the tools approved for the old one are asked about again.

    An approval names the tool list, not the command, so it would silently carry over.
    """
    changed = load_definitions().get(name) != definition
    save_server(name, definition)
    if changed:
        GrantStore().revoke(f"mcp:{name}")


# --- following an agent -----------------------------------------------------


def overview() -> dict[str, Any]:
    """What the agents on this computer have and which of them are followed. No secrets: names of variables only."""
    found = _ask("scan", "--from", ",".join(AGENTS))
    state = _read_state()
    return {
        "ok": True,
        "following": state["following"],
        "skills": [{key: row[key] for key in ("agent", "id", "name", "summary", "source", "warnings")}
                   | {"installed_as": state["skills"].get(_key(row), {}).get("id")} for row in found["skills"]],
        "servers": [{"agent": row["agent"], "name": row["name"], "runs": _runs(row["definition"]), "warnings": row["warnings"],
                     "installed": row["name"] in state["servers"]} for row in found["servers"]],
        "problems": found["problems"],
        "account_skipped": found["account_skipped"],
    }


def _runs(definition: dict[str, Any]) -> str:
    # Arguments can hold keys, so only the program or the address is shown.
    return str(definition.get("url") or definition["command"][0]).split("?")[0]


def follow(registry: SkillRegistry, agents: list[str]) -> dict[str, Any]:
    with _locked():
        state = _read_state()
        fresh = [agent for agent in agents if agent not in state["following"]]
        state["following"] = [agent for agent in AGENTS if agent in {*state["following"], *agents}]
        # Following anew is the person's word that they want all of it again.
        state["declined"] = [key for key in state["declined"] if key.partition(":")[0] not in fresh]
        _write_state(state)
    found = _ask("scan", "--from", ",".join(state["following"]))
    return {"ok": True, "following": state["following"], "changes": apply(registry, found), "problems": found["problems"]}


def unfollow(agents: list[str]) -> dict[str, Any]:
    with _locked():
        state = _read_state()
        state["following"] = [agent for agent in state["following"] if agent not in agents]
        _write_state(state)
    return {"ok": True, "following": state["following"],
            "note": "What was installed stays; remove it with --skill-op uninstall and --mcp-op remove."}


def apply(registry: SkillRegistry, found: dict[str, Any]) -> list[dict[str, Any]]:
    """Make Kvist hold what ``found`` (a scan) says the followed agents have; returns what changed."""
    with _locked():
        state = _read_state()
        following = set(state["following"])
        # A source that could not be read this time is not one that is gone.
        unread = {f"{problem['agent']}:{problem['source']}" for problem in found["problems"]}
        changes: list[dict[str, Any]] = []
        try:
            _apply_skills(registry, state, [row for row in found["skills"] if row["agent"] in following], unread,
                          following & set(found["present"]), changes)
            _apply_servers(state, [row for row in found["servers"] if row["agent"] in following], unread,
                           following - {p["agent"] for p in found["problems"] if p.get("servers_unknown")}, changes)
        finally:
            _write_state(state)
    return changes


def _apply_skills(registry: SkillRegistry, state: dict[str, Any], rows: list[dict[str, Any]], unread: set[str],
                  readable: set[str], changes: list[dict[str, Any]]) -> None:
    here = {_key(row) for row in rows} | unread
    for key, known in list(state["skills"].items()):
        if registry.active_version(known["id"]) is None:
            # The person uninstalled it in Kvist: it stays away.
            del state["skills"][key]
            state["declined"].append(key)
        elif key not in here and known.get("followed") and key.partition(":")[0] in readable:
            registry.uninstall(known["id"])
            del state["skills"][key]
            changes.append({"what": "skill", "change": "removed", "id": known["id"], "from": AGENTS[key.partition(":")[0]]})
    for row in rows:
        key = _key(row)
        known = state["skills"].get(key)
        if known is None and (key in state["declined"] or any(row["content"] == other["content"] for other in state["skills"].values())):
            # Agents share skill folders: the same files are one skill in Kvist.
            continue
        if known is None or known["version"] != row["version"]:
            try:
                done = _install(registry, state, Path(row["source"]), row["agent"])
            except (TranslateError, RegistryError, ManifestError, OSError) as error:
                changes.append({"what": "skill", "change": "failed", "id": row["id"], "from": AGENTS[row["agent"]], "error": str(error)})
                continue
            changes.append({"what": "skill", "change": "updated" if known else "added", **done})
        state["skills"][key]["followed"] = True


def _apply_servers(state: dict[str, Any], rows: list[dict[str, Any]], unread: set[str], readable: set[str],
                   changes: list[dict[str, Any]]) -> None:
    configured = load_definitions()
    here = {f"{row['agent']}:mcp:{row['name']}" for row in rows} | unread
    for name, known in list(state["servers"].items()):
        if name not in configured:
            del state["servers"][name]
            state["declined"].append(f"{known['agent']}:mcp:{name}")
        elif known["agent"] in readable and f"{known['agent']}:mcp:{name}" not in here:
            remove_server(name)
            GrantStore().revoke(f"mcp:{name}")
            del state["servers"][name]
            changes.append({"what": "server", "change": "removed", "id": name, "from": AGENTS[known["agent"]]})
    seen: set[str] = set()
    for row in rows:
        name, agent, definition = row["name"], row["agent"], row["definition"]
        known = state["servers"].get(name)
        own = known is None and name in load_definitions()
        if name in seen or own or f"{agent}:mcp:{name}" in state["declined"] or (known and known["agent"] != agent):
            continue
        seen.add(name)
        digest = hashlib.sha256(json.dumps(definition, sort_keys=True).encode("utf-8")).hexdigest()
        if known and known["digest"] == digest:
            continue
        mine = {key: value for key, value in configured.get(name, {}).items() if key in _KVIST_SERVER_KEYS}
        try:
            put_server(name, {**definition, **mine})
        except McpError as error:
            changes.append({"what": "server", "change": "failed", "id": name, "from": AGENTS[agent], "error": str(error)})
            continue
        state["servers"][name] = {"agent": agent, "digest": digest}
        changes.append({"what": "server", "change": "updated" if known else "added", "id": name, "from": AGENTS[agent],
                        "runs": _runs(definition), "warnings": row["warnings"]})


def start(notice: Callable[[str], None]) -> None:
    """Follow in the background for as long as this process runs; called again, it goes over to what is followed now."""
    global _watcher, _watched
    try:
        following = _read_state()["following"]
    except JsonStorageError as error:
        _log.warning("translated.json cannot be read: %s", error)
        return
    if following == _watched and (not following or (_watcher is not None and _watcher.poll() is None)):
        return
    stop()
    if not following:
        return
    try:
        # Its stdin closes with this process, however that ends, and the watcher ends then.
        _watcher = subprocess.Popen([_program(), "--translate", "watch", "--from", ",".join(following)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    creationflags=_NO_WINDOW)
    except (TranslateError, OSError) as error:
        _log.warning("other agents are not followed: %s", error)
        return
    _watched = following
    threading.Thread(target=_watch, args=(_watcher, notice), name="kvist-follow", daemon=True).start()


def stop() -> None:
    global _watcher, _watched
    if _watcher is not None:
        _watcher.kill()
        _watcher.wait()
    _watcher, _watched = None, []


def _watch(watcher: subprocess.Popen[bytes], notice: Callable[[str], None]) -> None:
    global _revision
    assert watcher.stdout is not None
    for line in watcher.stdout:
        try:
            found = json.loads(line)
            if not found.get("ok"):
                raise TranslateError(str(found.get("error")))
            changes = apply(SkillRegistry(), found)
        except (TranslateError, RegistryError, ManifestError, McpError, JsonStorageError, OSError, ValueError) as error:
            _log.warning("a change of another agent was not taken over: %s", error)
            continue
        # Also without changes of its own: another window may have made them a moment earlier.
        _revision += 1
        if changes:
            notice(describe(changes, "en") + " / " + describe(changes, "ru"))


_CHANGES = {
    "en": {"added": "added", "updated": "updated", "removed": "removed", "failed": "not translated"},
    "ru": {"added": "добавлено", "updated": "обновлено", "removed": "удалено", "failed": "не переведено"},
}


def describe(changes: list[dict[str, Any]], language: str) -> str:
    """"Claude Code: updated pdf; added mcp:github"."""
    words = _CHANGES[language]
    by_agent: dict[str, list[str]] = {}
    for change in changes:
        name = f"mcp:{change['id']}" if change["what"] == "server" else change["id"]
        by_agent.setdefault(change["from"], []).append(f"{words[change['change']]} {name}")
    return " · ".join(f"{agent}: {', '.join(lines)}" for agent, lines in by_agent.items())
