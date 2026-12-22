# -*- coding: utf-8 -*-
"""Rebuild kernel/llm/model_prices.json from a LiteLLM price file you downloaded yourself.

Usage: python scripts/update_model_prices.py <litellm_prices.json>

The script never touches the network. Output prices are USD per 1M tokens; a price the
source does not state is written as null so the reader can tell "free" from "unknown".
``max_output_tokens`` is the model's output ceiling, copied as is (null when unstated).
The conversion is the one a running Kvist applies to the file it fetches itself
(``kernel/llm/price_source.py``).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.llm.price_source import convert, stamped  # noqa: E402, F401 - convert is the script's public name

OUTPUT = Path(__file__).resolve().parent.parent / "kernel" / "llm" / "model_prices.json"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    table = stamped(source)
    OUTPUT.write_text(json.dumps(table, indent=0, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(table['models'])} models -> {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
