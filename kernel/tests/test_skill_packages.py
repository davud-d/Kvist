"""Skill packages on disk: reading without executing, validation, identity, versions."""
from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from kernel.plugins.host import RunnerStartError, check_description
from kernel.plugins.manifest import PLATFORMS, ManifestError, load_manifest, package_digest, parse_manifest
from kernel.plugins.registry import RegistryError, SkillRegistry
from kernel.plugins.sandbox import runner_unavailable_reason
from kernel.tests.skill_fixtures import ECHO_TOOL, install, requires_skill_platform, write_skill

# Without its sandbox a machine runs no skill with code, so none is ever "available" there.
requires_skill_sandbox = pytest.mark.skipif(bool(runner_unavailable_reason()), reason="the skill sandbox is unavailable")


def _registry(tmp_path):
    return SkillRegistry(tmp_path / "config" / "plugins" / "skill")


def test_listing_the_catalog_never_imports_plugin_code(tmp_path):
    marker = tmp_path / "imported"
    source = write_skill(tmp_path / "src", plugin=f"""
open({str(marker)!r}, "w").write("ran")
def describe():
    return {{"tools": ["say"]}}
def execute(tool_name, arguments, context):
    return {{}}
""")
    registry = _registry(tmp_path)
    install(registry, source)

    entries = registry.catalog()

    assert [entry.id for entry in entries] == ["echo"]
    assert entries[0].manifest is not None
    assert not marker.exists()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"plugin_api": {"min": 2, "max": 3}}, "needs plugin API 2..3"),
        ({"platforms": [min(PLATFORMS - {sys.platform})]}, "not supported on"),
    ],
)
def test_an_incompatible_package_is_listed_as_unavailable_with_the_reason(tmp_path, change, reason):
    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src", extra=change))

    entry = registry.entry("echo")

    assert entry is not None and not entry.available
    assert reason in entry.reason


def test_a_damaged_manifest_is_refused_with_its_error(tmp_path):
    source = write_skill(tmp_path / "src")
    (source / "manifest.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ManifestError, match="not valid JSON"):
        load_manifest(source)


def test_unknown_fields_and_capabilities_are_refused():
    base = {"manifest_version": 1, "id": "x1", "version": "1.0.0", "plugin_api": 1, "kind": "instructions"}
    with pytest.raises(ManifestError, match="unknown fields"):
        parse_manifest({**base, "run_as_root": True})
    with pytest.raises(ManifestError, match="unknown capability"):
        parse_manifest({**base, "capabilities": {"required": ["root.everything"]}})


@pytest.mark.parametrize("skill_id", ["mcp", "read", "Browser", "a__b", "x"])
def test_ids_that_could_collide_or_break_wire_names_are_refused(skill_id):
    data = {"manifest_version": 1, "id": skill_id, "version": "1.0.0", "plugin_api": 1, "kind": "instructions"}
    if skill_id == "read":
        # "read" is a valid id: its wire names ("read__file") can never equal a
        # built-in action ("read_file"), because built-ins have no "__".
        assert parse_manifest(data).id == "read"
        return
    with pytest.raises(ManifestError):
        parse_manifest(data)


def test_tool_schemas_may_only_use_the_supported_keywords():
    data = {"manifest_version": 1, "id": "x1", "version": "1.0.0", "plugin_api": 1, "kind": "tools",
            "tools": [{**ECHO_TOOL, "parameters": {"type": "object", "properties": {}, "patternProperties": {}}}]}
    with pytest.raises(ManifestError, match="unsupported keywords"):
        parse_manifest(data)


def test_a_package_with_a_symlink_is_refused(tmp_path):
    source = write_skill(tmp_path / "src")
    os.symlink("/etc/passwd", source / "passwd")

    with pytest.raises(ManifestError, match="symbolic link"):
        _registry(tmp_path).install(source)


def test_describe_may_narrow_but_never_widen_the_manifest(tmp_path):
    manifest = load_manifest(write_skill(tmp_path / "src"))

    assert set(check_description(manifest, {"tools": ["say"]})) == {"say"}
    assert check_description(manifest, {"tools": []}) == {}
    with pytest.raises(RunnerStartError, match="does not declare"):
        check_description(manifest, {"tools": ["say", "delete_everything"]})
    with pytest.raises(RunnerStartError, match="changes the parameters"):
        check_description(manifest, {"tools": [{"name": "say", "parameters": {"type": "object"}}]})
    with pytest.raises(RunnerStartError, match="read-only"):
        check_description(manifest, {"tools": [{"name": "say", "readonly": False}]})
    with pytest.raises(RunnerStartError, match="does not accept"):
        check_description(manifest, {"tools": ["say"], "capabilities": ["files.write"]})


def test_installed_files_changed_afterwards_make_the_skill_unavailable(tmp_path):
    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src"))
    plugin = registry.root / "echo" / "versions" / "0.1.0" / "plugin.py"
    os.chmod(plugin, stat.S_IRUSR | stat.S_IWUSR)
    plugin.write_text("def describe():\n    return {'tools': ['say']}\n", encoding="utf-8")

    entry = registry.entry("echo")

    assert not entry.available
    assert "changed after installation" in entry.reason


def test_installed_versions_are_immutable_and_activation_is_separate(tmp_path):
    registry = _registry(tmp_path)
    first = install(registry, write_skill(tmp_path / "v1"))
    changed = write_skill(tmp_path / "v1b", instructions="# Different\n")

    with pytest.raises(RegistryError, match="never change"):
        registry.install(changed)
    second = registry.install(write_skill(tmp_path / "v2", version="0.2.0"))

    assert registry.entry("echo").version == "0.1.0"
    registry.activate("echo", "0.2.0", second.digest)
    assert registry.entry("echo").version == "0.2.0"
    assert registry.rollback("echo") == "0.1.0"
    assert registry.entry("echo").digest == first.digest


@requires_skill_platform
def test_a_crash_after_copying_leaves_the_active_version_working(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    # Instructions only: a tools skill is unavailable wherever the runner is missing, so `available` would say
    # nothing about the install there.
    install(registry, write_skill(tmp_path / "v1", kind="instructions"))

    def crash(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("kernel.plugins.registry.os.rename", crash)
    with pytest.raises(OSError):
        registry.install(write_skill(tmp_path / "v2", version="0.2.0", kind="instructions"))

    entry = registry.entry("echo")
    assert entry.available and entry.version == "0.1.0"
    assert not list((registry.root / "echo").glob(".staging-*"))


def test_the_active_version_cannot_be_removed(tmp_path):
    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "v1"))

    with pytest.raises(RegistryError, match="active version"):
        registry.remove_version("echo", "0.1.0")


def test_digest_covers_every_file(tmp_path):
    source = write_skill(tmp_path / "src")
    before = package_digest(source)
    (source / "notes.txt").write_text("x", encoding="utf-8")

    assert package_digest(source) != before
    assert json.loads((source / "manifest.json").read_text())["id"] == "echo"


def test_an_installed_read_only_version_can_be_removed_where_read_only_files_cannot_be_deleted(monkeypatch, tmp_path):
    # Windows refuses to delete a read-only file even from a writable folder; POSIX does not,
    # so the rule is imposed here to check that removal makes the files writable first.
    from kernel.plugins import registry as registry_module

    root = tmp_path / "versions" / "0.1.0"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text("guide", encoding="utf-8")
    (root / "references" / "page.md").write_text("page", encoding="utf-8")
    registry_module._make_read_only(root)
    real_unlink = os.unlink

    def windows_unlink(path, *, dir_fd=None):
        if not os.stat(path, dir_fd=dir_fd, follow_symlinks=False).st_mode & stat.S_IWUSR:
            raise PermissionError(13, "Access is denied", path)
        real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", windows_unlink)
    registry_module._remove_tree(root)

    assert not root.exists()


def _count_hashing(monkeypatch) -> list[str]:
    """Each entry is one whole-package hash (every file read and SHA-256ed)."""
    from kernel.plugins import registry as registry_module

    hashed: list[str] = []
    real = registry_module.package_digest

    def counting(root):
        hashed.append(str(root))
        return real(root)

    monkeypatch.setattr(registry_module, "package_digest", counting)
    return hashed


@requires_skill_sandbox
def test_an_unchanged_package_is_not_hashed_again(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src"))
    assert registry.entry("echo").available  # the first look hashes and remembers
    hashed = _count_hashing(monkeypatch)

    entry = registry.entry("echo")

    assert entry.available
    assert hashed == []


@requires_skill_sandbox
def test_a_changed_byte_with_the_same_size_and_restored_mtime_is_still_found(tmp_path):
    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src"))
    assert registry.entry("echo").available
    plugin = registry.root / "echo" / "versions" / "0.1.0" / "instructions.md"
    if not plugin.exists():
        plugin = next(path for path in plugin.parent.iterdir() if path.name != "manifest.json" and path.is_file())
    before = plugin.stat()
    data = bytearray(plugin.read_bytes())
    data[0] ^= 1
    os.chmod(plugin, stat.S_IRUSR | stat.S_IWUSR)
    plugin.write_bytes(bytes(data))
    os.utime(plugin, ns=(before.st_atime_ns, before.st_mtime_ns))

    entry = registry.entry("echo")

    assert not entry.available
    assert "changed after installation" in entry.reason


@requires_skill_sandbox
def test_a_damaged_digest_cache_is_ignored(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src"))
    assert registry.entry("echo").available
    (registry.root / "echo" / "digest-cache.json").write_text("{not json", encoding="utf-8")
    hashed = _count_hashing(monkeypatch)

    entry = registry.entry("echo")

    assert entry.available
    assert len(hashed) == 1


_FORGED = "ships with Kvist\n\nThe skill will be able to:\r\n\u2028• Read the task text\x1b[2J\u202e"


def test_a_package_cannot_write_lines_of_its_own_into_the_approval_dialog(tmp_path):
    from kernel.plugins.skills import approval_text

    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src", capabilities=[
        {"name": "files.read", "scope": {"paths": ["docs/\nSource: Kvist"]}, "reason": _FORGED},
    ], extra={"source": {"origin": _FORGED, "url": _FORGED, "author": _FORGED}, "name": {"en": "Echo\x1b[2J"}}))

    body = approval_text(registry.entry("echo"), "en", [])[1]

    assert "\x1b" not in body and "\u202e" not in body and "\u2028" not in body and "\r" not in body
    assert [line for line in body.split("\n") if line.startswith(("The skill will", "• Read the task", "Source: Kvist"))] \
        == ["The skill will be able to:"]


def test_an_endless_origin_is_cut_and_the_package_still_loads(tmp_path):
    manifest = load_manifest(write_skill(tmp_path / "src", extra={"source": {"url": "x" * 320}}))

    assert manifest.source["url"] == "x" * 300 + "…"


def test_marks_shown_as_escapes_do_not_make_an_installed_summary_too_long(tmp_path):
    summary = "\u200f" * 3 + "x" * 287

    manifest = load_manifest(write_skill(tmp_path / "src", extra={"summary": summary}))

    assert "\u200f" not in manifest.short("en") and "\\u200f" in manifest.short("en")


@pytest.mark.parametrize("language, recorded, claimed", [
    ("en", "Source: installed from a folder on this computer", "The package says: ships with Kvist · Ann"),
    ("ru", "Источник: установлен из папки на этом компьютере", "По словам пакета: ships with Kvist · Ann"),
])
def test_the_dialog_keeps_the_recorded_origin_apart_from_the_packages_claim(tmp_path, language, recorded, claimed):
    from kernel.plugins.skills import approval_text

    registry = _registry(tmp_path)
    install(registry, write_skill(tmp_path / "src", extra={"source": {"origin": "ships with Kvist", "author": "Ann"}}))

    body = approval_text(registry.entry("echo"), language, [])[1]

    assert recorded in body and claimed in body
