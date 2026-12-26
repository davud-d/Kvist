# -*- coding: utf-8 -*-
"""The native config operations (kernel/session-rs, ``config_ops.rs``) against the Python core.

``kvist-session --config-op`` and ``python -m kernel --config-op`` serve the same
requests on the same ``config.json``, and whichever is installed answers. Every
scenario here runs through both on identical config folders and must print the same
answer and leave the same file. The live model list and the OpenAI key check talk to
a local stand-in server, never to a provider.

The comparisons need the built program (``cargo build --release`` in
``kernel/session-rs``) and are skipped without it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from kernel.config import native as config_native
from kernel.llm.catalog import CATALOG
from kernel.providers.chatgpt_endpoints import PLAN_SCOPE
from kernel.session import native
from kernel.tests.test_model_names import NAMES

ROOT = Path(__file__).parents[2]
CRATE = ROOT / "kernel" / "session-rs" / "src"


@pytest.fixture
def binary(monkeypatch) -> str:
    monkeypatch.delenv(native.SESSION_BIN_ENV, raising=False)
    found = native.find_session_binary()
    if found is None:
        pytest.skip("kvist-session is not built (cargo build --release in kernel/session-rs)")
    return found


def clean_environment(config_dir: Path, **extra: str) -> dict[str, str]:
    """This machine's keys, models and overrides must not reach either implementation."""
    leaking = re.compile(r"(_API_KEY|_BASE_URL|_HEADERS)$|^(AGENT_|KVIST_|SEARCH_PROVIDER$)")
    environment = {key: value for key, value in os.environ.items() if not leaking.search(key)}
    environment.update({"KVIST_CONFIG_DIR": str(config_dir), "PYTHONIOENCODING": "utf-8", **extra})
    return environment


def run_python(config_dir: Path, op: str, payload: Any = None, **environment: str) -> tuple[int, dict]:
    command = [sys.executable, "-m", "kernel", *(["--config-info"] if op == "--config-info" else ["--config-op", op])]
    # A name that is no file switches the native program off: Python serves the request.
    env = clean_environment(config_dir, **{native.SESSION_BIN_ENV: str(config_dir / "no-program"), **environment})
    completed = subprocess.run(command, input=json.dumps(payload).encode(), capture_output=True, cwd=ROOT, env=env, timeout=120)
    return completed.returncode, json.loads(completed.stdout.decode("utf-8").strip().splitlines()[-1])


def run_native(binary: str, config_dir: Path, op: str, payload: Any = None, **environment: str) -> tuple[int, dict]:
    command = [binary, *(["--config-info"] if op == "--config-info" else ["--config-op", op])]
    completed = subprocess.run(command, input=json.dumps(payload).encode(), capture_output=True, env=clean_environment(config_dir, **environment), timeout=60)
    assert completed.stderr == b""
    return completed.returncode, json.loads(completed.stdout.decode("utf-8"))


def config_file(config_dir: Path) -> Any:
    path = config_dir / "config.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def run_both(tmp_path: Path, binary: str, seed: Any, steps: list[tuple[str, Any]], **environment: str) -> list:
    """Run ``steps`` in both implementations from the same config; both must answer and write alike."""
    folders = {}
    for side in ("python", "native"):
        folder = tmp_path / side
        folder.mkdir()
        if seed is not None:
            (folder / "config.json").write_text(json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        folders[side] = folder
    answers = []
    for op, payload in steps:
        expected = run_python(folders["python"], op, payload, **environment)
        actual = run_native(binary, folders["native"], op, payload, **environment)
        assert actual == expected, (op, payload)
        assert config_file(folders["native"]) == config_file(folders["python"]), (op, payload)
        answers.append(actual)
    return answers


SEEDED_CONFIG: dict[str, Any] = {
    "llm_provider": "DS",
    "role_selection": " coder ",
    "reasoning_effort": "XHIGH",
    "openai_api_key": "sk-saved",
    "qwen_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "llm_models": {
        "deepseek": {"fast": " deepseek-flash ", "smart": ""},
        "freeflow": {"fast": "llama-3.3-70b-versatile", "smart": "Gemini 3 Flash"},
        "openrouter": {"fast": "anthropic/claude-opus-5", "smart": "bad model"},
        "qwen": {"smart": "qwen3-max"},
        "kimi": {"fast": "k3"},
    },
    "custom_providers": {
        "zeta": {"label": "Zeta", "protocol": "anthropic", "base_url": " https://zeta.example/v1 ", "api_key": "",
                 "models": {"fast": "claude-x", "smart": 7}, "streaming": 1, "headers": {"X-A": " b ", "": "c", "Y": 3}},
        "alpha": {"base_url": "http://localhost:11434/v1", "api_key": "k", "models": {"fast": "qwen3", "smart": "gpt-oss"}},
        "broken": {"base_url": ""},
        "odd": "not a provider",
    },
    "claude_agent_connected": "yes",
    "chatgpt_oauth": {"active": "acct", "accounts": {"acct": {"access_token": "t", "lent": True, "scopes": [PLAN_SCOPE]}}},
    "api_settings": {"request_interval": 0, "max_retries": 7.6, "request_timeout": 9999, "dynamic_models": False, "response_cache": "yes"},
    "unrelated": {"kept": ["as", "is"]},
}


# --- The two implementations name the same things ------------------------------------------


def test_the_program_serves_exactly_the_operations_python_hands_it():
    source = (CRATE / "config_ops.rs").read_text(encoding="utf-8")
    listed = re.search(r"pub const CONFIG_OPS: \[&str; \d+\] = \[(.*?)\];", source, re.S)
    assert listed is not None
    assert set(re.findall(r'"([^"]+)"', listed.group(1))) == config_native.NATIVE_CONFIG_OPS


def test_the_program_knows_the_chatgpt_plan_scope():
    source = (CRATE / "config_info.rs").read_text(encoding="utf-8")
    assert f'pub const CHATGPT_PLAN_SCOPE: &str = "{PLAN_SCOPE}";' in source


def test_main_parses_every_native_operation():
    source = (ROOT / "kernel" / "main.py").read_text(encoding="utf-8")
    choices = re.search(r'"--config-op",\s*choices=\((.*?)\)', source, re.S)
    assert choices is not None
    assert config_native.NATIVE_CONFIG_OPS <= set(re.findall(r'"([^"]+)"', choices.group(1)))


def test_the_model_brand_patterns_need_no_lookaround():
    # Rust's regex has none; a pattern with it would not build in the program.
    for pattern, _brand in CATALOG["model_brands"]:
        assert "(?<" not in pattern and "(?=" not in pattern and "(?!" not in pattern


# --- Reading ------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [None, {}, SEEDED_CONFIG], ids=["no-file", "empty", "seeded"])
def test_the_saved_configuration_is_read_identically(tmp_path, binary, seed):
    run_both(tmp_path, binary, seed, [("get-config", None), ("--config-info", None), ("get-api-settings", None)])


def test_model_names_are_read_identically(tmp_path, binary):
    providers = {f"p{number}": {"base_url": "http://localhost/v1", "models": {"fast": model_id}} for number, model_id in enumerate(NAMES)}
    ((_code, info),) = run_both(tmp_path, binary, {"custom_providers": providers}, [("--config-info", None)])
    named = {model_id: name for entry in info["custom_providers"] for model_id, name in entry["model_names"].items()}
    assert named == NAMES


@pytest.mark.parametrize("kept", [
    {"etag": "x", "providers": {"deepseek": {"deepseek-flash": "DeepSeek V5 Flash 0115", "deepseek-v4-pro": 7},
                                "opencode-go": "not names", "gemini": {"gemini-4-neon": "Neon"}}},
    {"providers": []},
    None,
], ids=["kept", "misshapen", "broken-file"])
def test_the_names_kept_from_the_network_are_read_identically(tmp_path, binary, kept):
    seed = {"llm_models": {"opencode-go": {"fast": "deepseek-v4.1-flash"}, "gemini": {"fast": "models/gemini-4-neon"}}}
    (tmp_path / "config.json").write_text(json.dumps(seed), encoding="utf-8")
    (tmp_path / "model-names.json").write_text("{" if kept is None else json.dumps(kept), encoding="utf-8")
    expected = run_python(tmp_path, "--config-info")
    assert run_native(binary, tmp_path, "--config-info") == expected
    names = {entry["id"]: entry["model_names"] for entry in expected[1]["providers"]}
    fetched = bool(kept and kept["providers"])
    assert names["deepseek"]["deepseek-flash"] == ("DeepSeek V5 Flash 0115" if fetched else "DeepSeek V4.1 Flash 1214")
    assert names["deepseek"]["deepseek-v4-pro"] == "DeepSeek V4 Pro"
    assert names["opencode-go"]["deepseek-v4.1-flash"] == "DeepSeek V4.1 Flash 1214"
    assert names["gemini"]["models/gemini-4-neon"] == ("Neon" if fetched else "Gemini 4 Neon")


def test_environment_overrides_are_read_identically(tmp_path, binary):
    environment = {
        "OPENAI_API_KEY": "sk-env",
        "QWEN_API_KEY": "q",
        "GEMINI_API_KEY": "g",
        "AGENT_FAST_MODEL": "gemini-3.7-flash",
        "KVIST_REASONING_EFFORT": " Low ",
        "AGENT_API_INTERVAL": "",
    }
    run_both(tmp_path, binary, SEEDED_CONFIG, [("get-config", None), ("get-api-settings", None)], **environment)


@pytest.mark.parametrize(
    "store",
    [
        {"active": "a", "accounts": {"a": {"access_token": "t", "refresh_token": "r", "scopes": "openid " + PLAN_SCOPE}}},
        {"active": "a", "accounts": {"a": {"access_token": "t", "refresh_token": "r", "scopes": ["openid"]}}},
        {"active": "b", "accounts": {"a": {"access_token": "t", "refresh_token": "r", "scopes": [PLAN_SCOPE]}}},
        {"accounts": {}},
        "broken",
        {"accounts": []},
    ],
)
def test_a_chatgpt_sign_in_is_judged_identically(tmp_path, binary, store):
    run_both(tmp_path, binary, {"chatgpt_oauth": store}, [("get-config", None)])


# --- Changing -----------------------------------------------------------------------------


def test_effort_role_and_models_are_changed_identically(tmp_path, binary):
    run_both(
        tmp_path,
        binary,
        SEEDED_CONFIG,
        [
            ("set-effort", {"level": " HIGH "}),
            ("set-effort", {"level": "extreme"}),
            ("set-effort", None),
            ("set-role", {"role": "Reader"}),
            ("set-role", {"role": "pilot"}),
            ("set-models", {"provider": "ds", "models": {"fast": " deepseek-v4-pro ", "smart": None}}),
            ("set-models", {"provider": "openrouter", "models": {"fast": "x/y", "smart": "x/z"}}),
            ("set-models", {"provider": "custom:alpha", "models": {}}),
            ("set-models", {"provider": "qwen"}),
            ("set-models", {"models": {}}),
            ("get-config", None),
        ],
    )


def test_custom_providers_are_added_and_deleted_identically(tmp_path, binary):
    valid = {
        "name": " My-LLM2x ",
        "base_url": "llm.example/v1/",
        "api_key": " secret ",
        "models": {"fast": " small ", "smart": "large"},
        "headers": {"X-Team": " core ", "Empty": ""},
        "streaming": "yes",
    }
    run_both(
        tmp_path,
        binary,
        SEEDED_CONFIG,
        [
            ("add-custom-provider", valid),
            ("add-custom-provider", {**valid, "name": "local", "protocol": "Anthropic", "label": " Local box ", "headers": None}),
            ("add-custom-provider", {**valid, "name": ""}),
            ("add-custom-provider", {**valid, "name": "Bad Name!"}),
            ("add-custom-provider", {**valid, "protocol": "grpc"}),
            ("add-custom-provider", {**valid, "protocol": None}),
            ("add-custom-provider", {**valid, "base_url": "  "}),
            ("add-custom-provider", {**valid, "models": {"fast": "only-fast"}}),
            ("add-custom-provider", ["not", "an", "object"]),
            ("delete-custom-provider", {"name": "zeta"}),
            ("delete-custom-provider", {"name": "zeta"}),
            ("delete-custom-provider", {"name": " "}),
            ("delete-custom-provider", None),
            ("get-config", None),
        ],
    )


def test_api_settings_are_updated_identically(tmp_path, binary):
    run_both(
        tmp_path,
        binary,
        SEEDED_CONFIG,
        [
            ("update-api-settings", {"request_interval": 2.345, "max_retries": 2.5, "request_timeout": 60, "dynamic_models": True}),
            ("get-api-settings", None),
            ("update-api-settings", {"request_interval": 0, "max_retries": 3, "model_fallbacks": True}),
            ("update-api-settings", {"request_timeout": 1}),
            ("update-api-settings", {"max_retries": 11}),
            ("update-api-settings", {"retry_base_delay": "2"}),
            ("update-api-settings", {"response_cache": 1}),
            ("update-api-settings", []),
            ("get-api-settings", None),
        ],
        AGENT_API_INTERVAL="3",
    )


def test_a_provider_with_a_key_and_no_check_is_set_identically(tmp_path, binary):
    run_both(
        tmp_path,
        binary,
        SEEDED_CONFIG,
        [
            ("set-provider", {"provider": "deepseek", "api_key": " sk-ds "}),
            ("set-provider", {"provider": "openrouter", "api_key": "or-key"}),
            ("set-provider", {"provider": "openrouter", "api_key": "or-key", "model": "anthropic/claude-opus-5"}),
            ("set-provider", {"provider": "qwen", "api_key": "", "model": "qwen3-max"}),
            ("set-provider", {"provider": "kimi code", "api_key": "kimi-key"}),
            ("set-provider", {"provider": "freeflow", "api_key": "g-key"}),
            ("set-provider", {"provider": "custom:alpha", "api_key": "x"}),
            ("set-provider", {"provider": "", "api_key": "x"}),
            ("get-config", None),
        ],
        AGENT_SMART_MODEL="bad model",
    )


def test_full_reset_empties_the_config_identically(tmp_path, binary):
    run_both(tmp_path, binary, SEEDED_CONFIG, [("full-reset", None), ("get-config", None)])


def test_an_unreadable_config_is_reported_and_left_alone(tmp_path, binary):
    # Python's main() reads the saved role before it parses --config-op, so there a broken
    # config ends in a traceback; the texts here are the ones user_config raises.
    (tmp_path / "config.json").write_text("{broken", encoding="utf-8")
    assert run_native(binary, tmp_path, "get-config") == (1, {"ok": False, "error": "User config is invalid."})
    refused = run_native(binary, tmp_path, "set-effort", {"level": "low"})
    assert refused == (1, {"ok": False, "error": "User config is invalid; refusing to overwrite it."})
    assert (tmp_path / "config.json").read_text(encoding="utf-8") == "{broken"


# --- The network: a stand-in OpenAI-compatible server ------------------------------------------


class _StandIn(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the http.server hook name
        authorized = self.headers.get("Authorization") == "Bearer good"
        status, body = (200, {"object": "list", "data": [{"id": "gpt-b"}, {"id": "gpt-a"}, {"id": " "}]}) if authorized else (
            401,
            {"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}},
        )
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *_arguments: Any) -> None:
        pass


@pytest.fixture
def stand_in() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StandIn)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()
    server.server_close()


def test_an_openai_key_is_checked_and_saved_identically(tmp_path, binary, stand_in):
    run_both(
        tmp_path,
        binary,
        {},
        [
            ("set-provider", {"provider": "openai", "api_key": "wrong"}),
            ("set-provider", {"provider": "openai", "api_key": "good"}),
            ("get-config", None),
        ],
        OPENAI_BASE_URL=stand_in,
    )


def test_a_live_model_list_is_read_identically(tmp_path, binary, stand_in):
    answers = run_both(
        tmp_path,
        binary,
        {},
        [
            ("list-models", {"provider": "openai", "api_key": "good"}),
            ("list-models", {"provider": "openai", "api_key": ""}),
            ("list-models", {"provider": "custom:alpha", "api_key": "x"}),
            ("list-models", {"provider": "databricks", "api_key": "x"}),
        ],
        OPENAI_BASE_URL=stand_in,
    )
    assert answers[0] == (0, {"ok": True, "provider": "openai", "models": ["gpt-a", "gpt-b"],
                              "model_names": {"gpt-a": "GPT A", "gpt-b": "GPT B"}, "error": None})


def test_a_refused_model_list_is_reported_by_both(tmp_path, binary, stand_in):
    # The SDK words a refusal its own way; both name the provider and keep going without models.
    python_code, python_answer = run_python(tmp_path, "list-models", {"provider": "openai", "api_key": "bad"}, OPENAI_BASE_URL=stand_in)
    native_code, native_answer = run_native(binary, tmp_path, "list-models", {"provider": "openai", "api_key": "bad"}, OPENAI_BASE_URL=stand_in)
    assert python_code == native_code == 0
    for answer in (python_answer, native_answer):
        assert answer["models"] == []
        assert answer["error"].startswith("Could not fetch the model catalog from OpenAI (OpenAI: Error code: 401")


# --- The hand-over in kernel/__main__.py ------------------------------------------------------


def test_python_hands_a_config_request_to_the_program(tmp_path, binary):
    env = clean_environment(tmp_path, **{native.SESSION_BIN_ENV: binary})
    command = [sys.executable, "-m", "kernel", "--config-op", "set-effort"]
    completed = subprocess.run(command, input=b'{"level": "low"}', capture_output=True, cwd=ROOT, env=env, timeout=60)
    assert json.loads(completed.stdout) == {"ok": True, "effort": "low"}
    assert config_file(tmp_path) == {"reasoning_effort": "low"}


@pytest.mark.parametrize("op", ["claude-agent-login", "claude-agent-logout", "chatgpt-login", "chatgpt-accounts", "list-imports", "no-such-op"])
def test_the_program_hands_back_every_operation_it_does_not_serve(tmp_path, binary, op):
    completed = subprocess.run([binary, "--config-op", op], input=b"{}", capture_output=True, env=clean_environment(tmp_path), timeout=60)
    assert (completed.returncode, completed.stdout) == (config_native.SERVED_BY_PYTHON, b"")


@pytest.mark.skipif(os.name == "nt", reason="the stand-in is a shell script")
def test_a_program_older_than_config_operations_leaves_the_request_to_python(tmp_path):
    old = tmp_path / "kvist-session"
    old.write_text('#!/bin/sh\necho \'{"ok": false, "error": "unrecognized arguments: --config-op"}\'\nexit 1\n', encoding="utf-8")
    old.chmod(0o755)
    env = clean_environment(tmp_path, **{native.SESSION_BIN_ENV: str(old)})
    command = [sys.executable, "-m", "kernel", "--config-op", "set-effort"]
    completed = subprocess.run(command, input=b'{"level": "low"}', capture_output=True, cwd=ROOT, env=env, timeout=120)
    assert json.loads(completed.stdout) == {"ok": True, "effort": "low"}


def test_a_chatgpt_request_comes_back_to_python_with_its_payload(tmp_path, binary):
    env = clean_environment(tmp_path, **{native.SESSION_BIN_ENV: binary})
    handed_back = subprocess.run([binary, "--config-op", "list-models"], input=b'{"provider": "chatgpt"}', capture_output=True, env=env, timeout=60)
    assert (handed_back.returncode, handed_back.stdout) == (config_native.SERVED_BY_PYTHON, b"")
    command = [sys.executable, "-m", "kernel", "--config-op", "list-models"]
    completed = subprocess.run(command, input=b'{"provider": "chatgpt"}', capture_output=True, cwd=ROOT, env=env, timeout=60)
    answer = json.loads(completed.stdout.decode("utf-8").strip().splitlines()[-1])
    assert answer["provider"] == "chatgpt" and answer["models"] == []
