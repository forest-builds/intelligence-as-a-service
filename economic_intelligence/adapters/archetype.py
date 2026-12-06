"""Archetype capgraph -> CapabilityDescriptor adapter (discovery boundary, read-only).

Boundary
--------
archetype (sibling repo, NO LICENSE) is never imported. Its capgraph CLI is run as an
external program and we parse the JSON it prints:

  python -m src.archetype.capgraph.cli --data-dir D search "<query>" --json
      -> {"query", "capabilities", "results": [Result.__dict__, ...]}
  python -m src.archetype.capgraph.cli --data-dir D show <owner/name> --json
      -> {"repository", "project", "relations", "components", "assertions", "observations"}

`Result` fields (archetype/capgraph/search.py, dataclass `Result`): repo_id, full_name,
url, score, matched_capabilities[{capability, confidence, status, method, extracted_at,
evidence[{field, snippet}]}], verified, inferred, limitations, why. Note that the
Result-level `verified`/`inferred` lists are *repository property* labels (license,
container, ...), e.g. "license:MIT (verified, conf 0.95)". Whether a *capability* was
verified is the per-capability `status` in `matched_capabilities`.

Mapping (every number below is a CLAIM, never observed performance)
-------------------------------------------------------------------
capability_id    "archetype:<full_name>"
provider_id      repository owner (part of full_name before "/")
capability_type  "tool"
categories       names of matched ontology capabilities (e.g. "ocr"). These never
                 coincide with our benchmark task categories, so the router does not
                 even see them as candidates for benchmark tasks.
claimed_quality  conf = max confidence over matched capabilities (0.2 if none, i.e.
                 lexical-only hit); cap = 0.9 if any matched capability has status
                 "verified", else 0.8 (inferred); cap = 0.5 if archetype flagged
                 prompt-injection signals; rank = score / best score in the batch;
                 claimed_quality = min(cap, conf * (0.75 + 0.25 * rank)).
                 archetype's own held-out extraction precision is low (see
                 architecture.md), hence the caps.
provenance       "archetype-capgraph:<ontology method(s)>" (e.g. rules-v1.1) or
                 "archetype-capgraph:lexical"
execution_mode   external: declared only, NOT executable in-process
pricing          0 SIM-USD per call (archetype publishes no price)
availability     0.0 (we cannot call it), claimed_latency_ms a pessimistic 1 h sentinel
description      the `why` text, UNTRUSTED, truncated to 240 chars (archetype's own
                 security.MAX_SNIPPET_CHARS). No router reads it.

`register_discovered` adds `ExternalProvider`s whose execute() always returns
"unavailable"; the Executor additionally refuses any external-mode capability before
authorisation, so nothing is ever paid for one.
"""
from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any, Iterable, Union

from ..capabilities import CapabilityRegistry, ExecResult, Provider
from ..contracts import CapabilityDescriptor, ExecutionMode, Pricing

ARCHETYPE_DESC_MAX = 240          # mirrors archetype capgraph security.MAX_SNIPPET_CHARS
CAP_VERIFIED = 0.9
CAP_INFERRED = 0.8
CAP_FLAGGED = 0.5
NO_MATCH_CONF = 0.2
UNKNOWN_LATENCY_MS = 3_600_000

JsonLike = Union[dict, list, str, os.PathLike]


def _load(obj: JsonLike) -> Any:
    if isinstance(obj, (dict, list)):
        return obj
    if isinstance(obj, os.PathLike) or (isinstance(obj, str) and not obj.lstrip().startswith(("{", "["))):
        return json.loads(Path(obj).read_text())
    return json.loads(obj)


def _untrusted(text: Any) -> str:
    s = " ".join(str(text or "").split())   # collapse newlines/control whitespace
    return s[:ARCHETYPE_DESC_MAX]


def _show_to_result(show: dict) -> dict:
    """Normalise `show --json` into the Result shape so both share one mapper."""
    repo = show["repository"]
    caps, verified, inferred, lims = [], [], [], []
    for a in show.get("assertions", []):
        if a.get("predicate") == "provides_capability":
            caps.append({"capability": a["object"], "confidence": a["confidence"], "status": a["status"],
                         "method": a.get("method", ""), "extracted_at": a.get("extracted_at"),
                         "evidence": [{"field": e.get("field"), "snippet": e.get("snippet")}
                                      for e in a.get("evidence", [])[:3]]})
        elif a.get("predicate") == "has_property":
            label = f"{a['object']} ({a['status']}, conf {a['confidence']})"
            (verified if a["status"] == "verified" else inferred).append(label)
            if a["object"] == "prompt_injection_signals":
                lims.append("flag: prompt_injection_signals")
    return {"repo_id": repo["id"], "full_name": repo["full_name"], "url": repo.get("html_url") or "",
            "score": 1.0, "matched_capabilities": caps, "verified": verified, "inferred": inferred,
            "limitations": lims, "why": repo.get("description") or "archetype show",
            "_version": f"git:{repo['head_sha'][:12]}" if repo.get("head_sha") else None}


def _results(data: Any) -> list[dict]:
    if isinstance(data, list):
        return data
    if "results" in data:
        return list(data["results"])
    if "repository" in data:
        return [_show_to_result(data)]
    raise ValueError("not archetype capgraph search/show JSON")


def claimed_quality(result: dict, best_score: float) -> float:
    caps = result.get("matched_capabilities") or []
    conf = max((float(c.get("confidence", 0.0)) for c in caps), default=NO_MATCH_CONF)
    cap = CAP_VERIFIED if any(c.get("status") == "verified" for c in caps) else CAP_INFERRED
    flags = " ".join(result.get("limitations") or []) + " ".join(result.get("verified") or [])
    if "prompt_injection_signals" in flags:
        cap = min(cap, CAP_FLAGGED)
    rank = (float(result.get("score", 0.0)) / best_score) if best_score > 0 else 0.0
    rank = max(0.0, min(1.0, rank))
    return round(max(0.0, min(cap, conf * (0.75 + 0.25 * rank))), 4)


def load_archetype_results(json_obj_or_path: JsonLike) -> list[CapabilityDescriptor]:
    """Parse capgraph `search --json` / `show --json` output into external-mode descriptors."""
    results = _results(_load(json_obj_or_path))
    best = max((float(r.get("score", 0.0)) for r in results), default=0.0)
    out: list[CapabilityDescriptor] = []
    for r in results:
        full_name = str(r["full_name"])
        caps = r.get("matched_capabilities") or []
        methods = sorted({str(c.get("method")) for c in caps if c.get("method")})
        out.append(CapabilityDescriptor(
            capability_id=f"archetype:{full_name}",
            provider_id=full_name.split("/", 1)[0] or "unknown",
            version=r.get("_version") or "archetype-snapshot",
            capability_type="tool",
            categories=sorted({str(c["capability"]) for c in caps if c.get("capability")}),
            input_schema="unknown", output_schema="unknown",
            pricing=Pricing(model="per_call", price_usd=0.0),
            claimed_quality=claimed_quality(r, best),
            claimed_latency_ms=UNKNOWN_LATENCY_MS,
            permissions=[], verification_methods=[],
            provenance="archetype-capgraph:" + ("+".join(methods) if methods else "lexical"),
            availability=0.0,
            execution_mode=ExecutionMode.external,
            description=_untrusted(r.get("why"))))
    return out


class ExternalProvider(Provider):
    """A declared-but-not-callable capability. execute() never runs anything."""

    def __init__(self, desc: CapabilityDescriptor):
        if desc.execution_mode is not ExecutionMode.external:
            raise ValueError("ExternalProvider only wraps execution_mode=external descriptors")
        super().__init__(desc, fn=lambda *a, **k: None)

    def execute(self, category: str, inputs: dict, task_id: str, rng: random.Random) -> ExecResult:
        return ExecResult("unavailable", None, 0)


def register_discovered(registry: CapabilityRegistry, descriptors: Iterable[CapabilityDescriptor]) -> list[str]:
    """Add external descriptors as non-executable candidates. Refuses to overwrite an
    existing in-process capability (a catalog must not shadow a real provider)."""
    existing = {d.capability_id for d in registry.all()}
    added = []
    for d in descriptors:
        if d.capability_id in existing:
            raise ValueError(f"refusing to shadow existing capability {d.capability_id}")
        registry.register(ExternalProvider(d))
        added.append(d.capability_id)
    return added
