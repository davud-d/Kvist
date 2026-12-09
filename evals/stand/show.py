# -*- coding: utf-8 -*-
"""Condense a scenario transcript: show.py ROUND NAME [--full]."""
from __future__ import annotations

import json
import sys

from paths import round_dir


def clip(text: str, limit: int) -> str:
    text = str(text).replace("\n", " ⏎ ")
    return text if len(text) <= limit else text[:limit] + "…"


def main() -> None:
    round_name, name = sys.argv[1], sys.argv[2]
    full = "--full" in sys.argv
    limit = 100000 if full else 400
    out = round_dir(round_name) / "_out"
    streams: dict[str, str] = {}
    for raw in open(out / f"{name}.ndjson"):
        event = json.loads(raw)
        kind = event["type"]
        if kind == "harness_turn":
            print(f"\n===== TURN {event['index']}: {event['goal']}")
        elif kind == "plan":
            print(f"PLAN[{event['complexity']}]: " + " | ".join(event["plan"]))
        elif kind == "step":
            args = json.dumps(event["action_args"], ensure_ascii=False)
            print(f"  step {event['step']} [{event['plan_step']}] {event['action_type']} {clip(args, 160)}")
            if full:
                print(f"      thought: {clip(event['thought'], 600)}")
        elif kind == "status" and event.get("is_error"):
            print(f"  ! {clip(event['user_message'], 300)}")
        elif kind == "input_request":
            print(f"  HITL {event['kind']}: {event['title']} :: {clip(event.get('body', ''), 200)}")
        elif kind == "stream_chunk":
            streams[event["stream_id"]] = streams.get(event["stream_id"], "") + event["text"]
        elif kind == "stream_commit":
            print(f"  CHAT: {clip(event.get('text') or streams.get(event['stream_id'], ''), limit)}")
        elif kind == "final":
            print(f"  FINAL: {clip(event['message'], limit * 3)}")
        elif kind in {"error", "debug", "message"}:
            print(f"  {kind.upper()}: {clip(event.get('message') or event.get('markdown'), 300)}")
    hitl_file = out / f"{name}.hitl"
    hitl = hitl_file.read_text().strip() if hitl_file.exists() else "(run still in progress)"
    if hitl:
        print("\nHITL LOG:\n" + hitl)


if __name__ == "__main__":
    main()
