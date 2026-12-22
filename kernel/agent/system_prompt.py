# -*- coding: utf-8 -*-
"""Everything the main agent's model is sent, apart from the person's request.

The agent builds its requests with this module. Run by itself it prints the same
thing for a role, with the saved styles, and a placeholder for the request:

    python -m kernel.agent.system_prompt [--role universal] [--workspace DIR]

The prompt files keep their `== title ==` headers, which the runtime cuts by.
XML tags are put on at assembly, after every cut: a tag states where a part
ends, which a header line never does.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from kernel.agent.native_tools import native_role_prompt, opening_note
from kernel.llm.prompt_prefix import SELECTED_STYLE_MARKER
from kernel.llm.reasoning_effort import PERSISTENT, supports_persistent
from kernel.agent import image_generation
from kernel.agent import lite_mode
from kernel.agent import person_name
from kernel.context.system_context import workspace_instructions_context
from kernel.plan import end_session
from kernel.plan import plan_mode
from kernel.session.agent_logging import session_root

REQUEST_PLACEHOLDER = "{{USER_REQUEST}}"

_PROMPTS_ROOT = Path(__file__).resolve().parent.parent / "prompts"
# Role prompts and user-selectable styles are different kinds of text and live
# apart: prompts/system/ is ours, prompts/styles/ is the user's choice.
_PROMPT_DIR = _PROMPTS_ROOT / "system"
_STYLES_DIR = _PROMPTS_ROOT / "styles"

# ── Safety: detect stale prompts/prompts/ duplicate ──────────────────────
_STALE_PROMPT_DIR = _PROMPTS_ROOT / "prompts"
if _STALE_PROMPT_DIR.is_dir():
    import sys as _sys

    print(
        f"[kvist] WARNING: Stale prompt directory detected at {_STALE_PROMPT_DIR}.",
        "Code loads prompts from", _PROMPT_DIR,
        "— the duplicate is NOT used. Remove it to avoid confusion.",
        file=_sys.stderr,
    )

_PROMPT_CACHE: dict[str, str] = {}

# Not a role, so it can never collide with a _ROLE_PROMPT_FILES key.
_CONSTITUTION_KEY = "\x00constitution"
_PLAN_MODE_KEY = "\x00plan_mode"

_ROLE_PROMPT_FILES: dict[str, str] = {
    "coder": "coder_prompt.txt",
    "devops": "devops_prompt.txt",
    "reader": "reader_prompt.txt",
    "chat": "chat_prompt.txt",
    "universal": "universal_prompt.txt",
    "judge": "judge_prompt.txt",
    "commit": "commit_prompt.txt",
    "complete": "complete_prompt.txt",
    "complete_replace": "complete_replace_prompt.txt",
}


_HEADER_RE = re.compile(r"^== (?:([0-9ivx]+)\. )?(.+?) ==[ \t]*$", re.MULTILINE)


def tagged(name: str, body: str) -> str:
    return f"<{name}>\n{body.strip()}\n</{name}>"


def tag_sections(text: str) -> str:
    """Turn each `== title ==` section into a block tagged with its title.

    A section number stays as an attribute: the prompts refer to sections by it.
    """
    # split() yields the preamble, then (number, title, body) per header.
    preamble, *rest = _HEADER_RE.split(text)
    blocks = [preamble.strip()]
    for number, title, body in zip(rest[::3], rest[1::3], rest[2::3]):
        name = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
        opening = f'{name} n="{number}"' if number else name
        blocks.append(f"<{opening}>\n{body.strip()}\n</{name}>")
    return "\n\n".join(block for block in blocks if block)


# What several roles say in the same words lives once, in shared_<name>.txt: copies of
# it drifted apart, and a fix made in one role did not reach the others.
_SHARED_RE = re.compile(r"^\{\{(shared_\w+)\}\}", re.MULTILINE)


def _with_shared_parts(text: str) -> str:
    return _SHARED_RE.sub(lambda m: (_PROMPT_DIR / f"{m.group(1)}.txt").read_text(encoding="utf-8").strip(), text)


def _load_role_prompt(role: str) -> str:
    """Load and cache system prompt for the given role."""
    if role in _PROMPT_CACHE:
        return _PROMPT_CACHE[role]
    filename = _ROLE_PROMPT_FILES.get(role, "coder_prompt.txt")
    text = _with_shared_parts((_PROMPT_DIR / filename).read_text(encoding="utf-8").strip())
    _PROMPT_CACHE[role] = text
    return text


def _session_style_name(self, style_type: str) -> str:
    """The style this session was opened with, not the current global pick.

    One session, one style: `agent_logging.restore_session_document` stamps the
    choice when a session starts, so a plan built on step 0 and the steps that
    follow it always come from the same beliefs.
    """
    styles = getattr(self, "_session_styles", None)
    if isinstance(styles, dict):
        name = styles.get(style_type)
        if isinstance(name, str) and name.strip():
            return name

    from kernel.config.user_config import get_saved_style

    return get_saved_style(style_type)


def _read_style_prompt(self, style_type: str) -> str:
    """Text of this session's style for that family, "" when none.

    The prompt for each style lives in its own file under
    `prompts/styles/<chat|agents>/<slug>.txt`; a missing or empty file means
    "no style instruction". The file is read per call rather than cached, so an
    edit to the selected file lands on the next step; which file is selected is
    fixed for the session.
    """
    from kernel.config.user_config import style_slug

    slug = style_slug(_session_style_name(self, style_type))
    path = _STYLES_DIR / style_type / f"{slug}.txt"
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, NotADirectoryError):
        return ""


def _style_sections(self, role: str) -> tuple[str, str]:
    """The voice every style shares, and this session's style with its conversational accent.

    Read per call, like the style files. Chat inherits only the working
    style's voice section, never its instructions for carrying out work.
    """
    common = (_STYLES_DIR / "common.txt").read_text(encoding="utf-8").strip()
    prompt = _read_style_prompt(self, "chat" if role == "chat" else "agents")
    parts = [prompt]
    if role == "chat":
        working_style = _read_style_prompt(self, "agents")
        _, _, voice = working_style.partition("== how it sounds ==")
        voice = voice.split("\n== ", 1)[0].strip()
        if voice:
            parts.append(
                "== selected style conversation accent ==\n\n"
                "this adds the selected working style's emphasis to conversation. "
                "it shapes explanation, not access or permission to act.\n\n"
                + voice
            )
    return tag_sections(common), tag_sections("\n\n".join(part for part in parts if part))


def _load_plan_mode_section() -> str:
    """The PLAN MODE guidance shared by every role that changes files."""
    if _PLAN_MODE_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_PLAN_MODE_KEY] = (_PROMPT_DIR / "plan_mode.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_PLAN_MODE_KEY]


_VOICE_MODE_KEY = "\x00voice_mode"
_NARRATOR_KEY = "\x00narrator"
_PERSISTENT_KEY = "\x00persistent_work"


def _load_persistent_section() -> str:
    """The guidance for long unattended work (the persistent effort)."""
    if _PERSISTENT_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_PERSISTENT_KEY] = (_PROMPT_DIR / "persistent_work.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_PERSISTENT_KEY]


def _works_persistently(config) -> bool:
    """Whether the work loop of this run sends persistent requests."""
    # Lightweight agents in tests and tools carry only part of a config.
    if getattr(config, "reasoning_effort", "") != PERSISTENT or not getattr(config, "stream", False):
        return False
    return any(supports_persistent(config.provider, model) for model in (config.fast_model, config.smart_model))


def _load_voice_mode_section() -> str:
    """The VOICE MODE guidance for the roles whose answers are spoken."""
    if _VOICE_MODE_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_VOICE_MODE_KEY] = (_PROMPT_DIR / "voice_mode.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_VOICE_MODE_KEY]


def load_narrator_prompt() -> str:
    """The narrator's own system prompt: it is not a role and never sees the role prompts."""
    if _NARRATOR_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_NARRATOR_KEY] = (_PROMPT_DIR / "narrator_prompt.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_NARRATOR_KEY]


def _load_constitution() -> str:
    """The layer above every role: what the work is, what outranks what.

    Cached like a role prompt. The commit prompt, which `_load_role_prompt`
    serves directly, deliberately goes without it: it turns a diff into a
    commit message and never speaks to the person.
    """
    if _CONSTITUTION_KEY in _PROMPT_CACHE:
        return _PROMPT_CACHE[_CONSTITUTION_KEY]
    text = (_PROMPT_DIR / "constitution.txt").read_text(encoding="utf-8").strip()
    _PROMPT_CACHE[_CONSTITUTION_KEY] = text
    return text


_MESSAGE_ETHICS_KEY = "\x00message_ethics"


def message_ethics() -> str:
    """The note that goes beside each of the person's messages, to the model only; no screen shows it.

    Beside the message rather than in the system prompt so it stays close to the words it is about.
    """
    if _MESSAGE_ETHICS_KEY in _PROMPT_CACHE:
        return _PROMPT_CACHE[_MESSAGE_ETHICS_KEY]
    text = (_PROMPT_DIR / "message_ethics.txt").read_text(encoding="utf-8").strip()
    _PROMPT_CACHE[_MESSAGE_ETHICS_KEY] = text
    return text


_RU_EXAMPLE = re.compile(r"<ru>(.*?)</ru>", re.DOTALL)
_OTHER_EXAMPLE = re.compile(r"<other>(.*?)</other>", re.DOTALL)


def localized_examples(text: str, language: str | None) -> str:
    """Keep the prompt's ``<ru>`` examples for a Russian request, ``<other>`` ones otherwise.

    Russian register words («щас», «ща гляну») and phrases («Нет, тут я поспорю») shown to
    every request were copied into answers to English ones: about half the English cases
    of stand run v42 came back partly or wholly in Russian.
    """
    russian = language == "ru"
    text = _RU_EXAMPLE.sub(lambda m: m.group(1) if russian else "", text)
    return _OTHER_EXAMPLE.sub(lambda m: "" if russian else m.group(1), text)


def _load_native_channel_section() -> str:
    if _NATIVE_CHANNEL_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_NATIVE_CHANNEL_KEY] = (_PROMPT_DIR / "native_tools.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_NATIVE_CHANNEL_KEY]


_NATIVE_CHANNEL_KEY = "__native_tools__"
_EXTENSIONS_KEY = "__extensions__"


def _load_extensions_section() -> str:
    """Skills, notes, past conversations, helpers, pause and questions: shared by the action roles."""
    if _EXTENSIONS_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_EXTENSIONS_KEY] = (_PROMPT_DIR / "extensions.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_EXTENSIONS_KEY]


def build_role_system_prompt(
    self, role: str, *, native_tools: bool = False, offer_end_session: bool = True
) -> str:
    """The constitution, the role prompt, this workspace's own instruction file,
    then the user's response style. The style comes last so runs that differ
    only in style share the longest prefix (``prompt_prefix.split_style_tail``
    finds the boundary).

    The instruction file and the style files are read on every call; the
    constitution and the role prompt are cached for the life of the process.
    When an edit reaches the model is up to the caller: chat rebuilds the
    prompt each turn, while an agent run builds it once and reuses it, to keep
    the provider's prompt cache.

    ``native_tools`` swaps the role prompt's text-mode protocol sections for the
    tool-call channel (``native_tools.native_role_prompt``). ``offer_end_session``
    false leaves the end_session block out even where the tool is available:
    chat's answer after the tool already acted in the turn.
    """
    if lite_mode.applies(self, role):
        return lite_mode.system_prompt(self, role, native_tools=native_tools)
    role_prompt = _load_role_prompt(role)
    if offer_end_session and end_session.available(self, role):
        role_prompt = end_session.offer_in_prompt(role_prompt, role)
    if image_generation.available(self, role):
        role_prompt = image_generation.with_tool_in_prompt(role_prompt, self.images.setup(self))
    if native_tools:
        role_prompt = native_role_prompt(role_prompt, _load_native_channel_section())
    from kernel.protocol.slash_command_table import slash_commands_context
    # Lightweight agents in tests and tools carry no resolved language; examples then go out in English.
    language = getattr(self._state, "response_language", None)
    constitution = tagged("constitution", tag_sections(localized_examples(_load_constitution(), language)))
    role_block = tagged("role_instructions", tag_sections(localized_examples(role_prompt, language)))
    base = f"{constitution}\n\n{role_block}\n\n{tagged('slash_commands', slash_commands_context())}"
    if plan_mode.offer_available(self) or self._state.plan_phase:
        base = f"{base}\n\n{tag_sections(_load_plan_mode_section())}"
    if role != "chat":
        base = f"{base}\n\n{tag_sections(_load_extensions_section())}"
        if _works_persistently(self.config):
            base = f"{base}\n\n{tag_sections(_load_persistent_section())}"
    from kernel.vision.media import media_instruction
    from kernel.vision.vision import vision_instruction
    base = f"{base}\n\n{tagged('vision', vision_instruction(self))}\n\n{tagged('media', media_instruction(self))}"
    # Read from the session root, not the executor's workspace: a best-of executor
    # works in a git worktree that has no instruction file, and every executor
    # has to carry the same text.
    project = workspace_instructions_context(session_root(self), role)
    if project:
        base = f"{base}\n\n{project}"
    person = person_name.prompt_section()
    if person:
        base = f"{base}\n\n{person}"
    # The style is the only thing best-of executors differ in, so it goes last
    # and everything before it stays byte-identical for the provider's prompt cache.
    shared_style, selected_style = _style_sections(self, role)
    # <response_style> opens before the shared voice and closes after the selected
    # style: the role prompts' injection guard names that block.
    base = f"{base}\n\n<response_style>\n{shared_style}"
    if selected_style:
        base = f"{base}\n\n{SELECTED_STYLE_MARKER}\n{selected_style}\n</selected_style>"
    base = f"{base}\n</response_style>"
    # Last: a fast model weighs the end of a long prompt most, and this section has to
    # outrank the style rules of the final answer that come before it.
    if role != "chat" and self.config.voice_mode:
        base = f"{base}\n\n{tag_sections(_load_voice_mode_section())}"
    if getattr(self.config, "dive_mode", False):
        instructions = (_PROMPT_DIR / "dive_mode.txt").read_text(encoding="utf-8").strip()
        base = f"{base}\n\n{tagged('dive_mode', instructions)}"
    return base


def request_for(agent, role: str, request: str, *, native_tools: bool) -> dict[str, Any]:
    """The first request of a turn in this role: its messages and tool definitions."""
    from kernel.agent.agent_runtime import _native_tool_defs

    state = agent._state
    state.current_agent_role = role
    state.user_goal = request
    agent.executor.set_active_role(role)
    system = build_role_system_prompt(agent, role, native_tools=native_tools and role != "chat")
    tools: list[dict[str, Any]] = []
    if role == "chat":
        user = agent._chat_turn_message(request, offer_tag=end_session.available(agent, role), earlier=[])
    else:
        user = agent._build_runtime_prompt(request, 1)
        if native_tools:
            if not lite_mode.applies(agent, role):
                user += opening_note(state.response_language)
            tools = _native_tool_defs(agent, role)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    return {"messages": messages, "tools": tools}


class _SilentUI:
    """A preview shows nothing but its own output."""

    def __getattr__(self, name: str):
        return lambda *args, **kwargs: None


def _preview_agent(workspace: Path):
    """An agent configured like an interactive run, without a model client."""
    from kernel.agent.agent import LocalAgent
    from kernel.agent.agent_state import AgentConfig
    from kernel.config.user_config import get_saved_models, get_saved_provider
    from kernel.llm.api_settings import apply_api_settings
    from kernel.main import resolve_reasoning_effort
    from kernel.sandbox.executor import SafeExecutor

    provider = get_saved_provider()
    models = get_saved_models(provider)
    config = AgentConfig(
        provider=provider,
        fast_model=models.get("fast", ""),
        smart_model=models.get("smart", ""),
        reasoning_effort=resolve_reasoning_effort(),
        persist_logs=False,
    )
    apply_api_settings(config)
    agent = LocalAgent(client=None, executor=SafeExecutor(workspace=workspace), config=config, ui=_SilentUI())
    # Set after construction: an agent born with them starts the self-update check.
    config.interactive = True
    config.end_session_enabled = True
    agent._set_environment_facts()
    return agent


def _uses_native_tools(agent) -> bool:
    """What an earlier probe found for this model; a preview never calls the provider."""
    from kernel.agent.agent_model import _recall_native_tools

    if os.environ.get("AGENT_NATIVE_TOOLS", "").strip() == "0":
        return False
    remembered = _recall_native_tools(agent, agent.config.fast_model)
    return remembered is None or bool(remembered.supported)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print what the model is sent, apart from the request.")
    parser.add_argument("--role", default="universal", choices=["universal", "coder", "devops", "reader", "chat"])
    parser.add_argument("--workspace", default=".")
    args = parser.parse_args(argv)
    agent = _preview_agent(Path(args.workspace).resolve())
    sent = request_for(agent, args.role, REQUEST_PLACEHOLDER, native_tools=_uses_native_tools(agent))
    for message in sent["messages"]:
        print(f"===== {message['role']} =====\n{message['content']}\n")
    if sent["tools"]:
        print(f"===== tools =====\n{json.dumps(sent['tools'], ensure_ascii=False, indent=2)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
