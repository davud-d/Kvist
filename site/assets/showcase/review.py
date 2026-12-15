# -*- coding: utf-8 -*-
"""Is a recorded run clean? Every action with ok / FAIL / EXIT (a nonzero exit), the answer, the cost.

    python3 review.py <workspace>
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path


def main() -> int:
    ws = Path(sys.argv[1])
    journal = sorted(glob.glob(str(ws / ".kvist/sessions/*.events.jsonl")))
    if not journal:
        print("no journal")
        return 1
    events = [json.loads(line)["event"] for line in open(journal[-1], encoding="utf-8")]
    failed = 0
    for e in events:
        kind = e["type"]
        if kind == "action_result":
            exit_code = e.get("exit_code")
            mark = "ok " if e["ok"] else "FAIL"
            if e["ok"] and exit_code not in (None, 0):
                mark = "EXIT"
            failed += 0 if mark == "ok " else 1
            print(f"  {mark} {e['action_type']:<20} {e['summary'][:110]}")
        elif kind in ("input_request", "approval", "question", "refusal", "error", "notice"):
            print(f"  !! {kind}: {json.dumps(e, ensure_ascii=False)[:200]}")
        elif kind == "usage" and e.get("kind") == "turn":
            print(f"  cost ${e.get('cost_usd', 0):.4f}  in={e['input_tokens']} out={e['output_tokens']}")
        elif kind == "final":
            print("  FINAL:", e["message"][:900].replace("\n", " / "))
    kinds = sorted({e["type"] for e in events})
    print(f"  failed or nonzero actions: {failed}; event kinds: {', '.join(kinds)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
