"""Structured, OpenTelemetry-shaped events with no dependencies.

The field names (trace_id, span_id, parent_span_id, name, attributes) follow the
OTel data model, so a later exporter can map them 1:1. One trace covers a root
task: intent, routing, delegation, execution, verification, settlement and learning.
"""
from __future__ import annotations

import json
import random
import uuid
from typing import Any, Optional


class Tracer:
    def __init__(self, rng: random.Random, enabled: bool = True):
        self.rng = rng
        self.enabled = enabled
        self.events: list[dict] = []

    def new_id(self, n: int = 16) -> str:
        return uuid.UUID(int=self.rng.getrandbits(128)).hex[:n]

    def emit(self, trace_id: str, name: str, parent: Optional[str] = None, **attrs: Any) -> str:
        sid = self.new_id(12)
        if self.enabled:
            self.events.append({"trace_id": trace_id, "span_id": sid, "parent_span_id": parent,
                                "name": name, "attributes": attrs})
        return sid

    def for_trace(self, trace_id: str) -> list[dict]:
        return [e for e in self.events if e["trace_id"] == trace_id]

    def dump(self, path: str, trace_id: Optional[str] = None) -> None:
        with open(path, "w") as f:
            for e in (self.for_trace(trace_id) if trace_id else self.events):
                f.write(json.dumps(e, default=str) + "\n")
