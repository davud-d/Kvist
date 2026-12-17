# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kernel.agent import agent_model, compaction, trajectory
from kernel.agent.agent_state import RunCancelled
from kernel.agent.compaction import (
    CompactionFailed,
    CompactionResult,
    Item,
    PASTE_MIN_TOKENS,
    compact,
    compaction_notice,
)
from kernel.agent.native_tools import NativeTurn, ToolCall
from kernel.llm.reasoning_effort import reasoning_request_kwargs


def call(name: str, **arguments) -> tuple[str, dict]:
    return name, arguments


class Surgeon:
    """Scripted surgeon: each entry is one reply, a list of (tool, arguments) or an Exception."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[list[dict]] = []

    def __call__(self, _agent, _model, messages, _tools, **_ignored):
        self.requests.append(json.loads(json.dumps(messages)))
        reply = self.replies.pop(0) if self.replies else [call("done")]
        if isinstance(reply, Exception):
            raise reply
        calls = [ToolCall(f"t{len(self.requests)}-{i}", name, json.dumps(args)) for i, (name, args) in enumerate(reply)]
        return NativeTurn(content="", tool_calls=calls, input_tokens=100, output_tokens=10)

    def results(self, request: int = -1) -> list[str]:
        return [m["content"] for m in self.requests[request] if m["role"] == "tool"]


@pytest.fixture
def agent(agent_factory):
    return agent_factory(fast_model="surgeon-m", stream=False)


@pytest.fixture
def surgeon(monkeypatch):
    def install(*replies):
        fake = Surgeon(replies)
        monkeypatch.setattr(agent_model, "_request_native_turn", fake)
        return fake

    return install


def lines(n: int, prefix: str = "line") -> str:
    return "\n".join(f"{prefix} {i}" for i in range(1, n + 1))


def items() -> list[Item]:
    return [
        Item(1, "person", "request", "fix the failing test, do not touch setup.py"),
        Item(2, "call", "run_shell: pytest", "pytest -x", pair=3),
        Item(3, "output", "run_shell: pytest", lines(100, "out"), pair=2),
        Item(4, "agent", "reply", "looking at it"),
        Item(5, "output", "skill attach", "the skill's only copy of instructions", pinned=True),
    ]


def run(agent, tmp_path, its=None, **kwargs):
    kwargs.setdefault("reason", "limit")
    kwargs.setdefault("target_tokens", 10)
    return compact(agent, its or items(), session_root=tmp_path, session="s1", **kwargs)


def archive_dir(tmp_path, cid="c1"):
    return tmp_path / ".kvist" / "compact" / "s1" / cid


def test_trim_keeps_exact_original_lines_with_header_and_archive(agent, tmp_path, surgeon):
    surgeon([call("trim", item=3, keep=[[1, 3], [88, 90]], note="pytest run, 100 lines")])
    result = run(agent, tmp_path)
    change = result.changes[3]
    path = ".kvist/compact/s1/c1/3.txt"
    assert change.action == "trim" and change.archive == path and change.note == "pytest run, 100 lines"
    assert change.text == (
        f"✂ pytest run, 100 lines [original: {path}]\n"
        "[lines 1-3]\nout 1\nout 2\nout 3\n[lines 88-90]\nout 88\nout 89\nout 90"
    )
    assert result.tokens_after < result.tokens_before


def test_trim_with_empty_keep_leaves_only_the_note_line(agent, tmp_path, surgeon):
    surgeon([call("trim", item=3, keep=[], note="noise")])
    assert run(agent, tmp_path).changes[3].text == "✂ noise [original: .kvist/compact/s1/c1/3.txt]"


def test_retrim_replaces_and_ranges_merge(agent, tmp_path, surgeon):
    fake = surgeon([
        call("trim", item=3, keep=[[1, 2]], note="first"),
        call("trim", item=3, keep=[[10, 12], [5, 9], [12, 14], [50, 50]], note="second"),
    ])
    change = run(agent, tmp_path).changes[3]
    assert change.note == "second"
    assert "[lines 5-14]" in change.text and "[line 50]" in change.text and "first" not in change.text
    assert "out 1\n" not in change.text
    assert all(r.startswith("ok") for r in fake.results())


@pytest.mark.parametrize("keep", [[[0, 3]], [[5, 4]], [[1, 101]], [[1]], [["a", 2]], "all"])
def test_bad_ranges_are_an_error_result_and_leave_the_item(agent, tmp_path, surgeon, keep):
    fake = surgeon([call("trim", item=3, keep=keep, note="x")])
    result = run(agent, tmp_path)
    assert fake.results(1)[0].startswith("error")
    assert result.changes == {}
    assert not archive_dir(tmp_path).exists()


def test_keeping_every_line_is_refused(agent, tmp_path, surgeon):
    fake = surgeon([call("trim", item=3, keep=[[1, 100]], note="x")])
    assert run(agent, tmp_path).changes == {}
    assert "nothing would be cut" in fake.results(1)[0]


def test_drop_takes_the_pair_along_and_says_so(agent, tmp_path, surgeon):
    fake = surgeon([call("drop", items=[3], note="dead end: pytest needs a db")])
    result = run(agent, tmp_path)
    assert set(result.changes) == {2, 3}
    assert all(c.action == "drop" and c.text is None for c in result.changes.values())
    assert result.changes[2].note == "dead end: pytest needs a db" and result.changes[3].note == ""
    assert "Also removed with them: #2 (call run_shell: pytest)" in fake.results(1)[0]


def test_person_drop_is_refused(agent, tmp_path, surgeon):
    fake = surgeon([call("drop", items=[1, 4])])
    result = run(agent, tmp_path)
    assert result.changes == {}
    assert "person" in fake.results(1)[0] and "nothing was dropped" in fake.results(1)[0]


def test_pinned_is_refused_for_both_tools(agent, tmp_path, surgeon):
    fake = surgeon([call("drop", items=[5]), call("trim", item=5, keep=[], note="x")])
    assert run(agent, tmp_path).changes == {}
    assert all("pinned" in r for r in fake.results(1))


def test_drop_with_a_pinned_pair_is_refused_as_a_whole(agent, tmp_path, surgeon):
    its = items()
    its[3] = Item(4, "call", "attach", "x", pair=5)
    its[4] = Item(5, "output", "skill attach", "y", pair=4, pinned=True)
    fake = surgeon([call("drop", items=[4, 3])])
    assert run(agent, tmp_path, its).changes == {}
    assert "#5 is pinned" in fake.results(1)[0]


def test_person_trim_needs_a_paste(agent, tmp_path, surgeon):
    big = "the error is below\n" + "\n".join(f"log line {i} with some words in it" for i in range(1, 600))
    assert agent._count_tokens(big) >= PASTE_MIN_TOKENS
    its = [Item(1, "person", "request", "short ask"), Item(2, "person", "paste", big)]
    fake = surgeon([
        call("trim", item=1, keep=[], note="x"),
        call("trim", item=2, keep=[[1, 1]], note="log, 600 lines"),
    ])
    result = run(agent, tmp_path, its)
    assert "too short" in fake.results(1)[0]
    assert set(result.changes) == {2} and result.person_trimmed


def test_long_note_is_an_error_and_never_cut(agent, tmp_path, surgeon):
    fake = surgeon([
        call("trim", item=3, keep=[[1, 2]], note="n" * (compaction.NOTE_MAX_CHARS + 1)),
        call("drop", items=[4], note="n" * (compaction.NOTE_MAX_CHARS + 1)),
    ])
    assert run(agent, tmp_path).changes == {}
    assert all("shorten" in r for r in fake.results(1))
    surgeon([call("trim", item=1, keep=[[1, 2]], note="n" * compaction.NOTE_MAX_CHARS)])
    assert 1 in run(agent, tmp_path, [Item(1, "output", "big", lines(2000, "row"))]).changes


def test_trim_needs_a_note(agent, tmp_path, surgeon):
    fake = surgeon([call("trim", item=3, keep=[[1, 2]], note="  ")])
    assert run(agent, tmp_path).changes == {}
    assert "note is required" in fake.results(1)[0]


def test_unknown_item_and_tool_and_bad_json_do_not_raise(agent, tmp_path, surgeon, monkeypatch):
    fake = surgeon([call("trim", item=99, keep=[], note="x"), call("sew", item=1)])
    assert run(agent, tmp_path).changes == {}
    assert all(r.startswith("error") for r in fake.results(1))
    assert agent_model._request_native_turn is fake
    surgery = compaction._Surgery(agent, items(), target_tokens=1, archive_dir="a", page_tokens=100)
    assert surgery.run(ToolCall("c", "trim", "{nope"), 10**9)[0].startswith("error")


def test_archive_written_on_success_c1_then_c2(agent, tmp_path, surgeon):
    surgeon([call("trim", item=3, keep=[[1, 1]], note="n")])
    first = run(agent, tmp_path)
    surgeon([call("drop", items=[4], note="gone")])
    second = run(agent, tmp_path)
    assert (first.compaction_id, second.compaction_id) == ("c1", "c2")
    text = (archive_dir(tmp_path) / "3.txt").read_text(encoding="utf-8")
    assert text == "#3 output · run_shell: pytest\n\n" + lines(100, "out")
    assert (archive_dir(tmp_path, "c2") / "4.txt").read_text(encoding="utf-8") == "#4 agent · reply\n\nlooking at it"
    assert second.changes[4].archive == ".kvist/compact/s1/c2/4.txt"


def test_no_changes_writes_nothing(agent, tmp_path, surgeon):
    surgeon([call("done")])
    result = run(agent, tmp_path)
    assert result.changes == {} and not (tmp_path / ".kvist" / "compact").exists()


def test_provider_error_midway_is_compaction_failed_with_nothing_on_disk(agent, tmp_path, surgeon):
    surgeon([call("trim", item=3, keep=[[1, 1]], note="n")], RuntimeError("Error code: 400 - broken request"))
    with pytest.raises(CompactionFailed, match="400"):
        run(agent, tmp_path)
    assert not (tmp_path / ".kvist" / "compact").exists()


def test_cancellation_propagates(agent, tmp_path, surgeon):
    surgeon(RunCancelled())
    with pytest.raises(RunCancelled):
        run(agent, tmp_path)


def test_no_model_fails(agent_factory, tmp_path):
    with pytest.raises(CompactionFailed):
        run(agent_factory(fast_model="", compact_model=""), tmp_path)


def test_compact_model_wins_over_fast_model(agent_factory, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        agent_model, "_request_native_turn", lambda _a, model, *_r, **_k: seen.append(model) or NativeTurn(content="")
    )
    run(agent_factory(fast_model="fast", compact_model="surgeon"), tmp_path)
    assert seen == ["surgeon"]


def test_partitioning_toc_and_paging(agent, tmp_path, surgeon, monkeypatch):
    # window 40000 -> a part holds 20000 tokens, a read page 10000
    monkeypatch.setattr(compaction, "surgeon_window", lambda _agent, _model: 40000)
    its = [
        Item(1, "person", "request", "ask"),
        Item(2, "output", "huge", lines(6000, "row")),
        Item(3, "output", "huge too", lines(6000, "col")),
        Item(4, "agent", "reply", "tail"),
    ]
    fake = surgeon(
        [call("read", item=2, lines=[1, 6000])],
        [call("trim", item=2, keep=[[1, 1]], note="n")],
        [call("done")],
        [call("done")],
    )
    result = run(agent, tmp_path, its)
    firsts = [r[1]["content"] for r in fake.requests if len(r) == 2]
    assert len(firsts) == 2 and "part 1 of 2" in firsts[0] and "part 2 of 2" in firsts[1]
    toc = firsts[0].split("table of contents")[1].split("items of this part")[0]
    assert all(f"#{n} " in toc for n in (1, 2, 3, 4)) and "[trimmed" not in toc
    # an oversized item is shown as its first page, with the way to the rest
    assert "are not shown here: read(item=2, lines=[" in firsts[0] and "row 6000" not in firsts[0]
    # an earlier part's edit shows in a later part's table of contents
    assert "#2 output huge" in firsts[1] and "[trimmed: n]" in firsts[1].split("items of this part")[0]
    paged = next(m["content"] for r in fake.requests for m in r if m["role"] == "tool" and "[showing " in m["content"])
    assert "of the 1-6000 asked" in paged and "continues" in paged
    assert 2 in result.changes


def test_read_pages_never_cut_silently(agent):
    surgery = compaction._Surgery(agent, [Item(1, "output", "x", lines(500))], target_tokens=1, archive_dir="a", page_tokens=200)
    first = surgery.run(ToolCall("c", "read", json.dumps({"item": 1})), 10**9)[0]
    shown = int(first.split("[showing 1-")[1].split(" ")[0])
    assert 0 < shown < 500 and f"lines=[{shown + 1}, 500]" in first
    nxt = surgery.run(ToolCall("c", "read", json.dumps({"item": 1, "lines": [shown + 1, 500]})), 10**9)[0]
    assert f"\n{shown + 1}| line {shown + 1}\n" in nxt or f"{shown + 1}| line {shown + 1}" in nxt


def test_surgeon_sees_numbered_lines_and_flags(agent, tmp_path, surgeon):
    fake = surgeon([call("done")])
    run(agent, tmp_path, target_tokens=50)
    text = fake.requests[0][1]["content"]
    assert "#3 output of #2 · run_shell: pytest · 100 lines" in text
    assert "  1| out 1" in text and "100| out 100" in text
    assert "[person — cannot be dropped]" in text and "[pinned — cannot be changed]" in text
    assert "table of contents" not in text and "target: ~50 tokens" in text
    assert fake.requests[0][0]["content"] == compaction.load_compact_prompt()


def test_max_rounds_ends_the_part_and_keeps_edits(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(compaction, "MAX_ROUNDS_PER_PART", 3)
    fake = surgeon(*[[call("trim", item=3, keep=[[r, r]], note="n")] for r in (1, 2, 3, 4, 5)])
    result = run(agent, tmp_path)
    assert len(fake.requests) == 3 and result.calls == 3
    assert "[line 3]" in result.changes[3].text


def test_reply_without_tool_calls_ends_the_part(agent, tmp_path, surgeon):
    fake = surgeon([call("trim", item=3, keep=[[1, 1]], note="n")], [])
    run(agent, tmp_path)
    assert len(fake.requests) == 2


def test_usage_is_emitted_as_compact_cost_summed_and_context_untouched(agent, tmp_path, surgeon, monkeypatch):
    emitted = []
    agent._ui.print_usage = emitted.append
    monkeypatch.setattr(agent_model, "call_cost", lambda *_a: (0.25, False))
    before = agent._context_ledger.scale
    surgeon([call("trim", item=3, keep=[[1, 1]], note="n")], [call("done")])
    result = run(agent, tmp_path)
    assert [e["kind"] for e in emitted] == ["compact", "compact"] and result.calls == 2
    assert result.cost_usd == pytest.approx(0.5)
    assert "compact" not in agent_model._CONTEXT_USAGE_KINDS
    assert agent._context_ledger.scale == before


def test_unpriced_call_makes_cost_none(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(agent_model, "call_cost", lambda *_a: (None, False))
    surgeon([call("done")])
    assert run(agent, tmp_path).cost_usd is None


def _result(**kw):
    base = dict(compaction_id="c1", changes={}, tokens_before=742_000, tokens_after=231_000, calls=1,
                cost_usd=None, archive_dir=".kvist/compact/s1/c1")
    return CompactionResult(**{**base, **kw})


def test_notice_for_both_reasons():
    command = compaction_notice(_result(), "command")
    assert command.startswith("== context compacted ==\nreason: the person ran /compact\nbefore: 742k tokens · after: 231k tokens\n")
    assert "in .kvist/compact/s1/c1/ and\n.kvist/compact/s1/c1/index.txt lists every cut item" in command
    assert command.endswith("the person's messages are complete.")
    assert "reason: the conversation reached the context limit" in compaction_notice(_result(), "limit")


def test_notice_does_not_claim_a_trimmed_paste_is_complete():
    text = compaction_notice(_result(person_trimmed=True), "limit")
    assert "the person's messages are complete" not in text
    assert text.endswith("the person's own words are complete; long pastes in their messages may be cut.")


def test_surgeon_prompt_file_is_loadable_and_named_in_doctor():
    from kernel.config import doctor

    assert "compact_prompt.txt" in doctor._PROMPT_FILES
    assert compaction.load_compact_prompt().startswith("you are Kvist — context surgeon.")


# ── the surgeon is not the agent ────────────────────────────────────────────


class RecordingUI:
    """A UI with every channel the agent's own calls use; the surgeon must touch none of them."""

    def __init__(self):
        self.shown: list[str] = []
        self.usage: list[dict] = []
        self.debug: list[str] = []

    def set_thinking(self, *_a, **_k):
        self.shown.append("set_thinking")

    def end_thinking(self, *_a, **_k):
        self.shown.append("end_thinking")

    def print_call_begin(self, *_a, **_k):
        self.shown.append("print_call_begin")

    def print_call_stream(self, *_a, **_k):
        self.shown.append("print_call_stream")

    def update_live(self, *_a, **_k):
        self.shown.append("update_live")

    def print_usage(self, usage):
        self.usage.append(usage)

    def debug_print(self, message):
        self.debug.append(message)

    def print_error(self, message):
        self.shown.append("print_error")

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *_a, **_k: None


class StreamingClient:
    """An OpenAI-style client that streams: reasoning first, then each call in two fragments."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        calls = self.replies.pop(0) if self.replies else [call("done")]
        chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
            content=None, reasoning_content="the surgeon is thinking about item 3", tool_calls=None))])]
        for index, (name, arguments) in enumerate(calls):
            raw = json.dumps(arguments)
            for first, text in ((True, raw[:5]), (False, raw[5:])):
                function = SimpleNamespace(name=name if first else None, arguments=text)
                piece = SimpleNamespace(index=index, id=f"c{index}" if first else None, function=function)
                chunks.append(SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                    content=None, reasoning_content=None, tool_calls=[piece]))]))
        chunks.append(SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10)))
        return chunks


class Narrator:
    def __init__(self):
        self.heard = []

    def note_reasoning(self, text):
        self.heard.append(text)


def test_surgeon_reaches_neither_the_persons_screen_nor_the_narrator(agent_factory, tmp_path):
    agent = agent_factory(fast_model="surgeon-m", stream=True, reasoning_effort="max")
    agent._ui = RecordingUI()
    agent._narrator = Narrator()
    agent._last_reasoning_seconds = 7.0
    agent.client = StreamingClient(
        [call("trim", item=3, keep=[[1, 2]], note="n"), call("drop", items=[4], note="gone")],
    )
    result = run(agent, tmp_path)
    assert agent.client.requests[0]["stream"] is True and set(result.changes) == {3, 4}
    assert agent._ui.shown == [] and agent._narrator.heard == []
    assert agent._last_reasoning_seconds == 7.0
    # the cost still goes through the agent's own usage channel
    assert [u["kind"] for u in agent._ui.usage] == ["compact", "compact"][: len(agent._ui.usage)] and agent._ui.usage


def test_surgeon_asks_for_no_reasoning_whatever_the_run_uses(agent_factory, tmp_path):
    agent = agent_factory(fast_model="surgeon-m", stream=True, reasoning_effort="max")
    agent.client = StreamingClient([call("done")])
    run(agent, tmp_path)
    expected = reasoning_request_kwargs(agent.config.provider, "false", "surgeon-m")
    assert compaction.SURGEON_EFFORT == "false"
    assert agent.client.requests[0]["reasoning_effort"] == expected["reasoning_effort"]
    assert agent.config.reasoning_effort == "max"


def test_surgeon_writes_no_trajectory_or_exchange_record(agent_factory, tmp_path, monkeypatch):
    monkeypatch.setenv(trajectory.TRAJECTORY_DIR_ENV, str(tmp_path / "traj"))
    agent = agent_factory(fast_model="m", stream=True)
    agent._run_id = "run1"
    agent.client = StreamingClient([call("done")])
    run(agent, tmp_path)
    assert not (tmp_path / "traj").exists()
    assert not list((tmp_path / ".kvist").rglob("*.exchanges.jsonl"))


def test_esc_still_stops_the_surgeon(agent_factory, tmp_path):
    agent = agent_factory(fast_model="m", stream=True)
    agent.client = StreamingClient([call("done")])
    agent._cancel_event.set()
    with pytest.raises(RunCancelled):
        run(agent, tmp_path)


# ── one huge line ───────────────────────────────────────────────────────────


def test_one_enormous_line_is_shown_in_parts_and_kept_exactly(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(compaction, "surgeon_window", lambda _a, _m: 20000)
    blob = "".join(f"key{i}=value{i};" for i in range(40000))
    assert agent._count_tokens(blob) > 100_000
    its = [Item(1, "person", "ask", "look at it"), Item(2, "output", "curl", blob)]
    fake = surgeon([call("read", item=2, lines=[1, 389])], [call("trim", item=2, keep=[[3, 4], [9, 9]], note="two pieces")])
    result = run(agent, tmp_path, its)
    size = compaction.LONG_LINE_CHARS
    assert agent._count_tokens(fake.requests[0][1]["content"]) < 20000 * 0.6
    assert "numbered parts" in fake.requests[0][1]["content"] and "1+ " not in fake.requests[0][1]["content"]
    assert fake.results(1)[0].startswith("#2 output")
    kept = result.changes[2].text.split("\n", 1)[1]
    assert kept == f"[parts 3-4]\n{blob[2 * size:4 * size]}\n[part 9]\n{blob[8 * size:9 * size]}"


@pytest.mark.parametrize("seed", range(25))
def test_kept_ranges_are_exact_substrings_of_the_original(agent, seed):
    import random

    rng = random.Random(seed)
    size = compaction.LONG_LINE_CHARS
    rows = [
        "".join(rng.choice("abc é\t\r") for _ in range(rng.choice([0, 5, size, size + 1, 3 * size + 7])))
        for _ in range(rng.randint(1, 8))
    ]
    text = "\n".join(rows)
    surgery = compaction._Surgery(agent, [Item(1, "output", "x", text)], target_tokens=1, archive_dir="a", page_tokens=10**6)
    units = len(surgery.lines[1])
    assert surgery.kept_text(1, 1, units) == (text[:-1] if text.endswith("\n") else text)
    for _ in range(10):
        start = rng.randint(1, units)
        end = rng.randint(start, units)
        kept = surgery.kept_text(1, start, end)
        assert kept in text
        # a range of whole lines is exactly those lines of the original
        line_of = []
        for index, flag in enumerate(surgery.continues[1]):
            line_of.append((line_of[-1] if line_of else -1) + (0 if flag else 1))
        whole_end = end == units or not surgery.continues[1][end]
        if not surgery.continues[1][start - 1] and whole_end:
            assert kept == "\n".join(text.split("\n")[line_of[start - 1]:line_of[end - 1] + 1])


# ── tools ───────────────────────────────────────────────────────────────────


def test_a_later_drop_does_not_erase_an_earlier_note(agent, tmp_path, surgeon):
    its = items()
    fake = surgeon([call("drop", items=[2], note="tried pytest, needs a db, do not retry")], [call("drop", items=[3])])
    result = run(agent, tmp_path, its)
    assert result.changes[2].note == "tried pytest, needs a db, do not retry"
    assert fake.results(2)[-1].startswith("error") and "needs a note of its own" in fake.results(2)[-1]


def test_a_trim_that_would_grow_the_item_is_refused(agent, tmp_path, surgeon):
    its = [Item(1, "person", "ask", "do it"), Item(2, "output", "tiny", "ok")]
    fake = surgeon([call("trim", item=2, keep=[], note="nothing here")])
    result = run(agent, tmp_path, its)
    assert result.changes == {} and "not smaller" in fake.results(1)[0]


def test_reads_beyond_the_room_are_refused_and_the_cuts_still_happen(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(compaction, "surgeon_window", lambda _a, _m: 20000)
    its = [Item(1, "person", "ask", "go"), Item(2, "output", "big", lines(6000, "row")), Item(3, "agent", "reply", lines(40, "r"))]
    fake = surgeon(
        [call("read", item=2, lines=[1, 6000]), call("read", item=2, lines=[2000, 6000]), call("read", item=2, lines=[3000, 6000])],
        [call("trim", item=3, keep=[[1, 1]], note="n")],
    )
    result = run(agent, tmp_path, its)
    answers = fake.results(1)
    assert answers[0].startswith("#2")
    assert "no room left for reading in this part" in answers[2]
    assert 3 in result.changes


def test_the_table_of_contents_is_part_of_the_parts_budget(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(compaction, "surgeon_window", lambda _a, _m: 20000)
    its = [Item(n, "output", f"run_shell: some long command line number {n} with its arguments", lines(25, f"o{n}_")) for n in range(1, 301)]
    fake = surgeon(*[[call("done")]] * 60)
    run(agent, tmp_path, its)
    firsts = [r[1]["content"] for r in fake.requests if len(r) == 2]
    assert len(firsts) > 1
    assert all(agent._count_tokens(text) <= 20000 * 0.55 for text in firsts)


def _trim(surgery, number, note="n"):
    reply = surgery.run(ToolCall("c", "trim", json.dumps({"item": number, "keep": [[1, 1]], "note": note})), 10**9)[0]
    assert reply.startswith("ok"), reply


def test_the_table_shows_size_before_and_now_and_the_note_of_what_was_done(agent):
    its = [Item(n, "output", f"run_shell: cmd {n}", lines(400, f"o{n}_")) for n in range(1, 5)]
    surgery = compaction._Surgery(agent, its, target_tokens=1, archive_dir="a", page_tokens=200)
    _trim(surgery, 1, "the build log, only its first line kept")
    surgery.run(ToolCall("c", "drop", json.dumps({"items": [2, 3], "note": "two stale listings"})), 10**9)
    before = f"~{compaction._k(surgery.base[1])}"
    after = f"~{compaction._k(surgery.tokens[1])}"

    assert surgery.toc_line(1) == f"#1 output run_shell: cmd 1 {before} -> {after} [trimmed: the build log, only its first line kept]"
    assert surgery.toc_line(2).endswith("[dropped: two stale listings]")
    # the note of a group stands once, on its first item
    assert surgery.toc_line(3).endswith("-> ~0 [dropped]")
    assert surgery.toc_line(4) == f"#4 output run_shell: cmd 4 ~{compaction._k(surgery.base[4])}"


def test_a_later_part_is_told_the_earlier_parts_are_finished_and_why(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(compaction, "surgeon_window", lambda _a, _m: 40000)
    its = [Item(n, "output", f"run_shell: cmd {n}", lines(3000, f"o{n}_")) for n in range(1, 7)]
    fake = surgeon([call("trim", item=1, keep=[[1, 1]], note="first lines only")], [call("done")], [call("done")], [call("done")],
                   [call("done")], [call("done")])
    run(agent, tmp_path, its)
    firsts = [r[1]["content"] for r in fake.requests if len(r) == 2]
    assert len(firsts) >= 3
    assert "are finished" not in firsts[0] and "is finished" not in firsts[0]
    assert "part 1 of this conversation are finished" in firsts[1] and "parts 1-2 of this conversation are finished" in firsts[2]
    second = firsts[1]
    assert "stale" in second and "the work now is the items of this part" in second
    assert "-> ~" in second.split("items of this part")[0] and "[trimmed: first lines only]" in second


def test_the_notes_of_finished_parts_never_push_a_later_part_past_the_window(agent, tmp_path, surgeon, monkeypatch):
    window = 20000
    monkeypatch.setattr(compaction, "surgeon_window", lambda _a, _m: window)
    its = [Item(n, "output", f"run_shell: some long command line number {n} with its arguments", lines(25, f"o{n}_")) for n in range(1, 201)]
    note = "x" * compaction.NOTE_MAX_CHARS
    # part 1 trims every item of the conversation with the longest note there can be
    fake = surgeon([call("trim", item=n, keep=[[1, 1]], note=note) for n in range(1, 201)], *[[call("done")]] * 80)
    run(agent, tmp_path, its)
    firsts = [r[1]["content"] for r in fake.requests if len(r) == 2]
    assert len(firsts) > 1
    assert any(note in text for text in firsts[1:]) is False
    assert all(agent._count_tokens(text) <= window * (compaction.PART_WINDOW_SHARE + 0.1) + 200 for text in firsts)


def test_a_table_over_its_room_is_shown_without_notes(agent):
    its = [Item(n, "output", f"run_shell: cmd {n}", lines(30, f"o{n}_")) for n in range(1, 6)]
    surgery = compaction._Surgery(agent, its, target_tokens=1, archive_dir="a", page_tokens=200)
    surgery.toc_budget = surgery.toc_tokens()
    surgery.notes_room = 0
    for number in surgery.items:
        _trim(surgery, number, "a long note about what was cut")

    assert "a long note" not in surgery.toc_text() and "-> ~" in surgery.toc_text() and "[trimmed]" in surgery.toc_text()
    surgery.notes_room = 10000
    assert "[trimmed: a long note about what was cut]" in surgery.toc_text()


def test_the_last_part_is_not_left_with_the_scraps(agent):
    # 9 items of 5k and one of 5k: a plain fill of 25k makes parts of 25k and 25k; here 5 + 5 + 1 would leave 5k alone
    its = [Item(n, "output", f"cmd {n}", lines(600, f"o{n}_")) for n in range(1, 8)]
    surgery = compaction._Surgery(agent, its, target_tokens=1, archive_dir="a", page_tokens=200)
    cost = surgery.shown_cost(1, 10**9)
    limit = cost * 5
    parts = surgery.parts(limit)
    sizes = [sum(surgery.shown_cost(n, limit) for n in part) for part in parts]
    assert len(parts) == 2 and max(sizes) <= limit
    assert [len(part) for part in parts] == [4, 3]
    assert sorted(n for part in parts for n in part) == list(range(1, 8))


def test_balancing_never_makes_more_parts_than_a_plain_fill(agent):
    sizes = [3, 9, 4, 4, 8, 1, 7, 2, 6]
    its = [Item(n, "output", f"cmd {n}", lines(size * 100, f"o{n}_")) for n, size in enumerate(sizes, 1)]
    surgery = compaction._Surgery(agent, its, target_tokens=1, archive_dir="a", page_tokens=200)
    costs = {n: surgery.shown_cost(n, 10**9) for n in surgery.items}
    limit = max(costs.values()) * 2
    plain = surgery._packed(costs, limit)
    balanced = surgery.parts(limit)
    assert len(balanced) == len(plain)
    assert max(sum(costs[n] for n in part) for part in balanced) <= limit
    assert min(sum(costs[n] for n in part) for part in balanced) >= min(sum(costs[n] for n in part) for part in plain)


def test_a_table_of_contents_that_fills_the_window_fails_cleanly(agent, tmp_path, surgeon, monkeypatch):
    monkeypatch.setattr(compaction, "surgeon_window", lambda _a, _m: 4000)
    its = [Item(n, "output", f"run_shell: some long command line number {n} with its arguments", lines(25, f"o{n}_")) for n in range(1, 301)]
    surgeon()
    with pytest.raises(CompactionFailed, match="table of contents"):
        run(agent, tmp_path, its)


def test_index_lists_every_cut_item_even_an_unmarked_drop(agent, tmp_path, surgeon):
    surgeon([call("trim", item=3, keep=[[1, 1]], note="pytest\nrun"), call("drop", items=[4])])
    run(agent, tmp_path)
    index = (archive_dir(tmp_path) / "index.txt").read_text(encoding="utf-8").splitlines()
    assert index == [
        "#3 output · run_shell: pytest · trimmed · pytest run",
        "#4 agent · reply · dropped · no note",
    ]


def test_notice_does_not_claim_every_cut_is_marked():
    text = compaction_notice(_result(), "limit")
    assert "every cut is marked" not in text
    assert "may\nhave left no mark" in text and "index.txt lists every cut item" in text


# ── notes, retries, redaction, runtime items ────────────────────────────────


def test_a_note_may_not_cite_an_item_number(agent, tmp_path, surgeon):
    fake = surgeon([
        call("trim", item=3, keep=[[1, 2]], note="read again at #4"),
        call("drop", items=[4], note="superseded by #3"),
        call("trim", item=3, keep=[[1, 2]], note="fix for PR #135, see the later read"),
    ])
    result = run(agent, tmp_path)
    first, second, third = fake.results(1)
    assert "does not see item numbers" in first and "name the thing" in first
    assert "does not see item numbers" in second
    assert third.startswith("ok") and result.changes[3].note == "fix for PR #135, see the later read"
    assert 4 not in result.changes


def test_the_prompt_says_why_notes_do_not_cite_numbers():
    prompt = compaction.load_compact_prompt()
    assert "does not see the numbers" in prompt and "edited at #N" not in prompt
    assert "runtime message" in prompt


class _Status(Exception):
    def __init__(self, text, status):
        super().__init__(text)
        self.status_code = status


def test_a_transient_error_is_retried_whatever_its_wording(agent_factory, tmp_path, surgeon):
    agent = agent_factory(fast_model="m", stream=False, max_retries=3, retry_base_delay=0)
    fake = surgeon(
        RuntimeError("Error code: 503 - Account authentication is unavailable"),
        _Status("slow down", 429),
        [call("trim", item=3, keep=[[1, 1]], note="n")],
    )
    result = run(agent, tmp_path)
    assert len(fake.requests) == 4 and 3 in result.changes and result.calls == 2


def test_retries_end_with_compaction_failed(agent_factory, tmp_path, surgeon):
    agent = agent_factory(fast_model="m", stream=False, max_retries=3, retry_base_delay=0)
    fake = surgeon(*[RuntimeError("Error code: 502 - bad gateway")] * 5)
    with pytest.raises(CompactionFailed, match="502"):
        run(agent, tmp_path)
    assert len(fake.requests) == 3 and not (tmp_path / ".kvist" / "compact").exists()


@pytest.mark.parametrize(
    "error",
    [
        _Status("invalid api key", 401),
        _Status("bad request", 400),
        _Status("Error code: 429 - insufficient credit", 429),
        _Status("This model's maximum context length is 1000 tokens", 400),
        RuntimeError("Error code: 404 - model not found"),
    ],
)
def test_other_errors_are_not_retried(agent_factory, tmp_path, surgeon, error):
    agent = agent_factory(fast_model="m", stream=False, max_retries=3, retry_base_delay=0)
    fake = surgeon(error)
    with pytest.raises(CompactionFailed):
        run(agent, tmp_path)
    assert len(fake.requests) == 1


def test_escape_cancels_the_wait_between_retries(agent_factory, tmp_path, monkeypatch):
    agent = agent_factory(fast_model="m", stream=False, max_retries=5, retry_base_delay=30)
    attempts = []

    def fail_and_press_escape(*_args, **_kwargs):
        attempts.append(1)
        agent._cancel_event.set()
        raise RuntimeError("Error code: 503 - overloaded")

    monkeypatch.setattr(agent_model, "_request_native_turn", fail_and_press_escape)
    with pytest.raises(RunCancelled):
        run(agent, tmp_path)
    assert len(attempts) == 1


def test_archives_index_and_changes_are_redacted(agent, tmp_path, surgeon):
    secret = "sk-proj-" + "a" * 24
    its = [
        Item(1, "person", "ask", "go"),
        Item(2, "output", f"read_file: {secret}.txt", f"first\nTOKEN={secret}\nlast\n" + lines(30)),
    ]
    surgeon([call("trim", item=2, keep=[[1, 2]], note=f"the key {secret} was in it")])
    result = run(agent, tmp_path, its)
    folder = archive_dir(tmp_path)
    for path in (folder / "2.txt", folder / "index.txt"):
        assert secret not in path.read_text(encoding="utf-8")
    change = result.changes[2]
    assert secret not in change.text and secret not in change.note and change.text.startswith("✂ ")


def test_runtime_items_are_shown_as_such_and_can_be_cut(agent, tmp_path, surgeon):
    its = [
        Item(1, "person", "ask", "go"),
        Item(2, "runtime", "background job finished", lines(60, "job")),
        Item(3, "runtime", "earlier cut notes", lines(5, "n")),
    ]
    fake = surgeon([call("trim", item=2, keep=[[1, 3]], note="job output"), call("drop", items=[3])])
    result = run(agent, tmp_path, its)
    shown = fake.requests[0][1]["content"]
    assert "#2 runtime message · background job finished · 60 lines" in shown
    assert set(result.changes) == {2, 3} and "[person" not in shown.split("#2")[1].split("\n")[0]
    with pytest.raises(ValueError):
        run(agent, tmp_path, [Item(1, "system", "x", "y")])


def test_a_note_with_line_breaks_is_one_line_with_its_archive_path(agent, tmp_path, surgeon):
    surgeon([call("trim", item=3, keep=[[1, 2]], note="first line\n  second   line\n")])

    change = run(agent, tmp_path).changes[3]

    assert change.note == "first line second line"
    header = change.text.split("\n", 1)[0]
    assert header == "✂ first line second line [original: .kvist/compact/s1/c1/3.txt]"


# ── corrections: a drop can be undone, and no note is lost silently ────────────


def correction_items() -> list[Item]:
    long = lines(30, "x")
    return [
        Item(1, "person", "request", "fix it"),
        Item(2, "call", "replace_in_file path=a.py", "old", pair=3),
        Item(3, "output", "replace_in_file path=a.py", long, pair=2),
        Item(4, "agent", "reply", long),
        Item(5, "call", "run_shell: pytest", "pytest", pair=6),
        Item(6, "output", "run_shell: pytest", long, pair=5),
        Item(7, "agent", "reply", long),
    ]


def test_the_real_sequence_the_pairs_are_named_and_a_trim_brings_a_dropped_item_back(agent, tmp_path, surgeon):
    fake = surgeon(
        [call("drop", items=[2, 4, 5, 7], note="added the fixtures and the test (content below)")],
        [call("trim", item=3, keep=[[1, 2]], note="the diff, first lines")],
        [call("trim", item=6, keep=[[1, 1]], note="pytest run, first line")],
    )

    result = run(agent, tmp_path, correction_items())

    first, second, third = fake.results(1)[-1], fake.results(2)[-1], fake.results(3)[-1]
    assert "Also removed with them: #3 (output of #2 replace_in_file path=a.py), #6 (output of #5 run_shell: pytest)" in first
    assert second.startswith("ok") and "back" in second and "#2 (call replace_in_file path=a.py)" in second
    assert third.startswith("ok") and "#5" in third
    # Both pairs are whole again; what stays dropped is the two replies, and the note went to the first of them.
    assert {n: c.action for n, c in result.changes.items()} == {3: "trim", 4: "drop", 6: "trim", 7: "drop"}
    assert [c.note for c in result.changes.values() if c.action == "drop"] == ["added the fixtures and the test (content below)", ""]
    assert result.changes[4].note.startswith("added the fixtures")


def test_a_note_whose_items_all_came_back_goes_away(agent, tmp_path, surgeon):
    surgeon(
        [call("drop", items=[4], note="a reply that did not matter")],
        [call("trim", item=4, keep=[[1, 1]], note="the reply, first line")],
    )

    result = run(agent, tmp_path, correction_items())

    assert set(result.changes) == {4} and result.changes[4].action == "trim"
    assert "a reply that did not matter" not in json.dumps({n: c.note for n, c in result.changes.items()})


def test_the_whole_group_can_be_dropped_again_with_a_corrected_note(agent, tmp_path, surgeon):
    fake = surgeon(
        [call("drop", items=[2, 4], note="added the fixtures (content below)")],
        [call("drop", items=[2, 3, 4], note="replaced a call in a.py and read the reply")],
    )

    result = run(agent, tmp_path, correction_items())

    assert fake.results(2)[-1].startswith("ok") and "replaced the earlier drop" in fake.results(2)[-1]
    assert {n: c.note for n, c in result.changes.items()} == {2: "replaced a call in a.py and read the reply", 3: "", 4: ""}


def test_a_drop_that_covers_only_part_of_an_earlier_group_is_refused_and_says_how_to_correct(agent, tmp_path, surgeon):
    fake = surgeon(
        [call("drop", items=[2, 4], note="first note")],
        [call("drop", items=[4], note="second note")],
        [call("drop", items=[4, 2], note="")],
    )

    result = run(agent, tmp_path, correction_items())

    partial, empty = fake.results(2)[-1], fake.results(3)[-1]
    assert partial.startswith("error") and "#4 already dropped together with #2, #3" in partial
    assert "drop the whole group again with a new note (items 2, 3, 4)" in partial and "trim" in partial
    assert empty.startswith("error") and "needs a note of its own" in empty
    assert result.changes[2].note == "first note"


@pytest.mark.parametrize("seed", range(60))
def test_after_any_sequence_of_cuts_and_corrections_every_note_is_still_there_exactly_once(agent, seed):
    import random

    rng = random.Random(seed)
    its = [Item(1, "person", "request", "go")]
    for k in range(5):
        its += [Item(2 + k * 3, "call", f"c{k}", "arg", pair=3 + k * 3), Item(3 + k * 3, "output", f"c{k}", lines(30, "o"), pair=2 + k * 3),
                Item(4 + k * 3, "agent", "reply", lines(30, "r"))]
    surgery = compaction._Surgery(agent, its, target_tokens=10, archive_dir=".kvist/compact/s/c1", page_tokens=10_000)
    pairs = {i.number: i.pair for i in its if i.pair}
    cuttable = [i.number for i in its if i.kind != "person"]
    model: list[tuple[set[int], str]] = []
    trimmed: set[int] = set()

    def dropped() -> set[int]:
        return set().union(*(items for items, _ in model)) if model else set()

    for serial in range(40):
        if rng.random() < 0.45:
            number = rng.choice(cuttable)
            # A call's one-word arguments cannot be made smaller: that trim is refused and changes nothing.
            reply, _ = surgery.run(ToolCall("t", "trim", json.dumps({"item": number, "keep": [[1, 1]], "note": f"trim {serial}"})), 10_000)
            if reply.startswith("ok"):
                back = {number} | ({pairs[number]} if number in pairs and pairs[number] in dropped() else set())
                model = [(items - back, note) for items, note in model]
                model = [(items, note) for items, note in model if items]
                trimmed.add(number)
        else:
            chosen = rng.sample(cuttable, rng.randint(1, 4))
            note = rng.choice(["", f"drop {serial}", f"drop {serial}"])
            # A pair whose other half is trimmed and was not named stays whole.
            going = [n for n in chosen if not (pairs.get(n) in trimmed and pairs[n] not in chosen)]
            wanted = set(going) | {pairs[n] for n in going if n in pairs}
            touched = [(items, n) for items, n in model if items & wanted]
            allowed = bool(wanted) and (not touched or (bool(note) and all(items <= wanted for items, _ in touched)))
            reply, _ = surgery.run(ToolCall("t", "drop", json.dumps({"items": chosen, "note": note})), 10_000)
            assert reply.startswith("ok: dropped") == allowed, (reply, model, wanted, note)
            if allowed:
                model = [g for g in model if g not in touched]
                model = [(items - wanted, n) for items, n in model]
                model.append((wanted, note))
                trimmed -= wanted
        changes = surgery.changes()
        expected = sorted(note for _, note in model if note)
        actual = sorted(c.note for c in changes.values() if c.action == "drop" and c.note)
        assert actual == expected, (seed, serial)
        assert {n for n, c in changes.items() if c.action == "drop"} == dropped()
        assert {n for n, c in changes.items() if c.action == "trim"} == trimmed


def test_the_prompt_does_not_teach_notes_that_point_below():
    prompt = compaction.load_compact_prompt()

    assert "read again below" not in prompt and "kept below" not in prompt
    assert "a note must be\ntrue then" in prompt and "put the fact itself in the note" in prompt
    assert "brings it back" in prompt


def _surgery_of(its):
    agent = SimpleNamespace(_count_tokens=lambda text: len(text) // 4)
    return compaction._Surgery(agent, its, target_tokens=1, archive_dir=".kvist/compact/s/c1", page_tokens=1000)


def _use(surgery, name, **arguments):
    return surgery.run(ToolCall("x", name, json.dumps(arguments)), 10_000)[0]


def test_dropping_a_call_does_not_take_its_trimmed_output_along():
    long = "\n".join(f"line {n} " + "x" * 40 for n in range(60))
    surgery = _surgery_of([
        Item(1, "agent", "reply", long),
        Item(2, "call", "read_file a.py", "a.py", pair=3),
        Item(3, "output", "read_file a.py", long, pair=2),
    ])
    _use(surgery, "trim", item=3, keep=[[5, 9]], note="kept the function that is being fixed")

    text = _use(surgery, "drop", items=[1, 2], note="looked around")
    assert "#2" in text and "#3" in text and "stay" in text
    assert surgery.edits[3].ranges == [(5, 9)] and 2 not in surgery.edits
    assert surgery.edits[1].note == "looked around"

    # Nothing else in the group: nothing happens, and the answer does not talk the surgeon into dropping both.
    alone = _use(surgery, "drop", items=[2])
    assert alone.startswith("ok: nothing to drop") and "name both" not in alone
    assert surgery.edits[3].action == "trim" and 2 not in surgery.edits

    # Both named: that is a decision about the output too.
    assert _use(surgery, "drop", items=[2, 3], note="superseded").startswith("ok")
    assert surgery.edits[3].action == "drop"


def test_a_surgeon_that_repeats_itself_ends_the_part_with_its_cuts(agent, tmp_path, surgeon):
    same = [call("trim", item=4, keep=[[1, 1]], note="the reply, first line")]
    surgeon(*[same for _ in range(compaction.MAX_ROUNDS_PER_PART)])

    result = run(agent, tmp_path, correction_items())

    assert result.calls == 2 and set(result.changes) == {4}

    surgery = _surgery_of([Item(1, "agent", "reply", "a long line of text\n" * 60)])
    _use(surgery, "trim", item=1, keep=[[1, 1]], note="first line")
    assert "nothing changed" in _use(surgery, "trim", item=1, keep=[[1, 1]], note="first line")


def test_the_prompt_says_whose_line_numbers_these_are():
    assert "not the file's" in compaction.load_compact_prompt()


def test_a_factual_note_of_several_hundred_characters_is_taken():
    surgery = _surgery_of([Item(1, "output", "read_file a.py", "some line of code\n" * 900)])
    reply = _use(surgery, "trim", item=1, keep=[[1, 5]], note="what the module holds and what was cut. " * 24)
    assert reply.startswith("ok"), reply


def test_a_large_item_is_not_dropped_without_a_word_about_it():
    surgery = _surgery_of([
        Item(1, "call", "read_file a.py", "a.py", pair=2),
        Item(2, "output", "read_file a.py", "some line of code\n" * 900, pair=1),
        Item(3, "agent", "reply", "fine"),
    ])
    silent = _use(surgery, "drop", items=[1, 3])
    assert silent.startswith("error") and "read_file a.py" in silent and not surgery.edits

    said = _use(surgery, "drop", items=[1, 3], note="a.py defines the parser")
    assert said.startswith("ok: dropped") and "read_file a.py" in said and "~4k" in said


@pytest.mark.parametrize(("working", "said", "not_said"), [
    (True, "in the middle of the person's latest request", "is answered"),
    (False, "is answered", "in the middle of"),
])
def test_the_surgeon_is_told_whether_the_request_is_still_being_worked_on(agent, tmp_path, surgeon, working, said, not_said):
    fake = surgeon([call("done")])
    run(agent, tmp_path, working=working)
    message = fake.requests[0][1]["content"]
    assert said in message and not_said not in message
