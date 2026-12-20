# -*- coding: utf-8 -*-
"""What goes to a vendor and what comes back: request whitelisting and usage reading, per wire format."""
from __future__ import annotations

from dataclasses import dataclass

from .llm_catalog import Catalog, Usage


class WireError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


@dataclass(slots=True)
class Prepared:
    body: dict
    model_id: str
    stream: bool
    max_tokens: int
    input_estimate: int
    prefix_hash: str


def prepare(wire: str, body: dict, allowed: frozenset[str], cat: Catalog, end_user: str) -> Prepared:
    """Rebuild the request from a whitelist and bound it (placeholder: copies the body)."""
    # Target: force model in `allowed`; strip costly modes; cap max_tokens; check the context cap; set the vendor's
    # end-user field to `end_user`; on the OpenAI wire force stream_options.include_usage when streaming.
    copied = dict(body)
    return Prepared(body=copied, model_id=str(copied.get("model", "")), stream=bool(copied.get("stream", False)),
                    max_tokens=int(copied.get("max_tokens", 0) or 0), input_estimate=0, prefix_hash="")


class UsageReader:
    """Collects the final usage of one call from its SSE events or its JSON answer (placeholder: never reports)."""

    def __init__(self, wire: str) -> None:
        self.wire = wire

    def feed_event(self, data: bytes) -> None:
        """One SSE `data:` payload."""

    def feed_body(self, body: bytes) -> None:
        """A non-streaming JSON answer."""

    @property
    def usage(self) -> Usage | None:
        """None until the vendor reported its final usage."""
        return None
