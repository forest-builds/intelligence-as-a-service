"""Benchmark task families: verifiable structured-data work.

Each family:
  * generates synthetic, public-safe inputs from a seeded RNG,
  * knows the ground truth *by construction* (the generator decides the answer and
    then renders it). No solver is used as the reference, so solver bugs are real,
  * classifies item difficulty with a cheap, observable feature extractor
    (only the input is used, never the truth),
  * optionally supports decomposition (split/merge) for recursive delegation.

Ground truth lives in a GroundTruthVault, separate from the TaskIntent. Routers
never see it. Only the verifier, simulated providers (labelled stand-ins) and
the experimenter's grader receive it.
"""
from __future__ import annotations

import csv
import io
import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Optional

LEVELS = ("easy", "medium", "hard")
LEVEL_RANK = {l: i for i, l in enumerate(LEVELS)}
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


# --------------------------------------------------------------------------- dates
def _gen_date_item(rng: random.Random, level: str) -> tuple[str, str]:
    d = date(2000, 1, 1) + timedelta(days=rng.randrange(0, 11000))
    iso = d.isoformat()
    if level == "easy":
        s = iso if rng.random() < 0.5 else f"{d.month:02d}/{d.day:02d}/{d.year}"
    elif level == "medium":
        s = f"{d.day:02d}.{d.month:02d}.{d.year}"
    else:
        s = (f"{MONTHS[d.month-1]} {d.day}, {d.year}" if rng.random() < 0.5
             else f"{d.day} {MONTHS[d.month-1][:3]} {d.year}")
    return s, iso


def _date_level(s: str) -> str:
    if any(c.isalpha() for c in s):
        return "hard"
    if "." in s:
        return "medium"
    return "easy"


# --------------------------------------------------------------------------- units
_METRIC = {"km": 1000.0, "m": 1.0, "cm": 0.01, "mm": 0.001}
_IMPERIAL = {"mi": 1609.344, "yd": 0.9144, "ft": 0.3048, "in": 0.0254}


def _gen_unit_item(rng: random.Random, level: str) -> tuple[str, float]:
    if level == "easy":
        u = rng.choice(list(_METRIC))
        v = round(rng.uniform(1, 999), rng.choice([0, 1, 2]))
        return f"{v:g} {u}", round(v * _METRIC[u], 4)
    if level == "medium":
        u = rng.choice(list(_IMPERIAL))
        v = round(rng.uniform(1, 500), rng.choice([0, 1]))
        return f"{v:g} {u}", round(v * _IMPERIAL[u], 4)
    if rng.random() < 0.5:
        ft, inch = rng.randrange(1, 9), rng.randrange(1, 12)
        return f"{ft} ft {inch} in", round(ft * 0.3048 + inch * 0.0254, 4)
    v = rng.randrange(1000, 99999)
    u = rng.choice(["m", "km"])
    return f"{v:,} {u}", round(v * _METRIC[u], 4)


def _unit_level(s: str) -> str:
    toks = s.split()
    if "," in s or len(toks) > 2:
        return "hard"
    if len(toks) == 2 and toks[1] in _IMPERIAL:
        return "medium"
    return "easy"


# --------------------------------------------------------------------------- contacts
_NAMES = ["alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi", "ivan", "judy"]
_DOMAINS = ["example.com", "example.org", "test.io", "sample.net"]


def _gen_contact_item(rng: random.Random, level: str) -> tuple[str, str]:
    name = rng.choice(_NAMES) + str(rng.randrange(1, 99))
    if level == "easy":
        email = f"{name}@{rng.choice(_DOMAINS)}"
        return f"Contact {email} for details", email
    if level == "medium":
        email = f"{name}.x+{rng.choice(['news', 'ops', 'dev'])}@mail.{rng.choice(['example.co.uk', 'my-site.org'])}"
        return f"Reach out to {email}.", email
    dom = rng.choice(_DOMAINS)
    host, tld = dom.rsplit(".", 1)
    email = f"{name}@{dom}"
    if rng.random() < 0.5:
        return f"write to {name} [at] {host} [dot] {tld} please", email
    return f"ping {name}(at){host}(dot){tld}!", email


def _contact_level(s: str) -> str:
    if "[at]" in s or "(at)" in s:
        return "hard"
    if "+" in s or "mail." in s:
        return "medium"
    return "easy"


# --------------------------------------------------------------------------- csv
_WORDS = ["alpha", "bravo", "delta", "echo", "kilo", "lima", "oscar", "tango"]


def _gen_csv_item(rng: random.Random, level: str) -> dict[str, str]:
    name, city = rng.choice(_WORDS).title(), rng.choice(_WORDS)
    if level == "easy":
        note = rng.choice(_WORDS)
    elif level == "medium":
        note = f"{rng.choice(_WORDS)}, {rng.choice(_WORDS)}"
    else:
        note = (f'he said "{rng.choice(_WORDS)}"' if rng.random() < 0.5
                else f"{rng.choice(_WORDS)}\n{rng.choice(_WORDS)}")
    return {"name": name, "city": city, "note": note, "qty": str(rng.randrange(1, 500))}


def _render_csv(records: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["name", "city", "note", "qty"], lineterminator="\n")
    w.writeheader()
    w.writerows(records)
    return buf.getvalue()


def _csv_level(text: str) -> str:
    # Cheap observable proxy: quote characters signal medium, doubled quotes or
    # a quoted newline signal hard. It reads the raw text only.
    if '""' in text or _quoted_newline(text):
        return "hard"
    if '"' in text:
        return "medium"
    return "easy"


def _quoted_newline(text: str) -> bool:
    inq = False
    for ch in text:
        if ch == '"':
            inq = not inq
        elif ch == "\n" and inq:
            return True
    return False


# --------------------------------------------------------------------------- family table
@dataclass(frozen=True)
class Family:
    name: str
    objective: str
    expected_output: str
    decomposable: bool


FAMILIES: dict[str, Family] = {
    "dates": Family("dates", "Normalize each date string to ISO-8601 (slash=US MM/DD/YYYY, dot=EU DD.MM.YYYY)",
                    "list[str ISO-8601], same order", True),
    "units": Family("units", "Convert each length measurement to meters (4 dp)",
                    "list[float meters], same order", True),
    "contacts": Family("contacts", "Extract all email addresses (de-obfuscate), sorted, unique, lowercase",
                       "list[str email], sorted unique", True),
    "csv": Family("csv", "Parse RFC-4180 CSV with header into records",
                  "list[dict[str,str]]", False),
}


@dataclass
class TaskSpec:
    """Generator output: what the principal submits plus hidden truth."""
    category: str
    inputs: dict[str, Any]
    truth: Any
    item_levels: list[str]
    item_truth: list[Any]

    @property
    def difficulty(self) -> str:
        return max(self.item_levels, key=lambda l: LEVEL_RANK[l])

    @property
    def heterogeneous(self) -> bool:
        return len(set(self.item_levels)) > 1


def generate(category: str, level: str, rng: random.Random, n_items: Optional[int] = None) -> TaskSpec:
    """level in LEVELS or 'mixed' (items drawn from all levels)."""
    n = n_items or rng.randrange(4, 9)
    levels = [rng.choice(LEVELS) if level == "mixed" else level for _ in range(n)]
    if level == "mixed" and len(set(levels)) == 1:
        levels[0] = "easy" if levels[0] != "easy" else "hard"
    if category == "dates":
        pairs = [_gen_date_item(rng, l) for l in levels]
        t = [p[1] for p in pairs]
        return TaskSpec(category, {"dates": [p[0] for p in pairs]}, t, levels, t)
    if category == "units":
        pairs = [_gen_unit_item(rng, l) for l in levels]
        t = [p[1] for p in pairs]
        return TaskSpec(category, {"values": [p[0] for p in pairs]}, t, levels, t)
    if category == "contacts":
        pairs = [_gen_contact_item(rng, l) for l in levels]
        return TaskSpec(category, {"lines": [p[0] for p in pairs]},
                        sorted({p[1].lower() for p in pairs}), levels, [p[1].lower() for p in pairs])
    if category == "csv":
        recs = [_gen_csv_item(rng, l) for l in levels]
        return TaskSpec(category, {"csv": _render_csv(recs)}, recs, levels, recs)
    raise ValueError(category)


def observe_features(category: str, inputs: dict) -> dict:
    """Observable context computed from the input alone (no truth leakage)."""
    if category == "dates":
        lv = [_date_level(s) for s in inputs["dates"]]
    elif category == "units":
        lv = [_unit_level(s) for s in inputs["values"]]
    elif category == "contacts":
        lv = [_contact_level(s) for s in inputs["lines"]]
    else:
        lv = [_csv_level(inputs["csv"])]
    return {"category": category,
            "difficulty": max(lv, key=lambda l: LEVEL_RANK[l]),
            "heterogeneous": len(set(lv)) > 1,
            "n_items": len(lv),
            "item_levels": lv}


# --------------------------------------------------------------------------- decomposition
def split(category: str, inputs: dict) -> Optional[dict[str, tuple[dict, list[int]]]]:
    """Split a heterogeneous task by observable item level -> {level: (sub_inputs, indices)}."""
    if not FAMILIES[category].decomposable:
        return None
    key = {"dates": "dates", "units": "values", "contacts": "lines"}[category]
    feats = observe_features(category, inputs)["item_levels"]
    groups: dict[str, list[int]] = {}
    for i, l in enumerate(feats):
        groups.setdefault(l, []).append(i)
    if len(groups) < 2:
        return None
    return {l: ({key: [inputs[key][i] for i in idx]}, idx) for l, idx in groups.items()}


def merge(category: str, n_items: int, parts: list[tuple[list[int], Any]]) -> Any:
    if category == "contacts":
        out = set()
        for _, o in parts:
            out |= set(o or [])
        return sorted(out)
    out: list[Any] = [None] * n_items
    for idx, o in parts:
        for i, v in zip(idx, o or []):
            out[i] = v
    return out


# --------------------------------------------------------------------------- grading
def _item_equal(category: str, a: Any, b: Any) -> bool:
    if category == "units":
        try:
            return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-3)
        except (TypeError, ValueError):
            return False
    return a == b


def item_correctness(category: str, output: Any, truth: Any) -> list[bool]:
    """Per-truth-item correctness. For contacts, extra emails mark everything wrong."""
    if output is None:
        return [False] * len(truth)
    if category == "contacts":
        if not isinstance(output, list):
            return [False] * len(truth)
        outs = set(output)
        extra = outs - set(truth)
        return [(t in outs) and not extra for t in truth]
    if not isinstance(output, list) or len(output) != len(truth):
        return [False] * len(truth)
    return [_item_equal(category, o, t) for o, t in zip(output, truth)]


def is_correct(category: str, output: Any, truth: Any) -> bool:
    return all(item_correctness(category, output, truth)) and output is not None


# --------------------------------------------------------------------------- corruption (simulated providers)
def corrupt_item(category: str, item: Any, rng: random.Random) -> Any:
    """Plausible, well-formed but wrong output. Passes schema checks by design."""
    if category == "dates":
        d = date.fromisoformat(item) + timedelta(days=rng.choice([-1, 1, 30]))
        return d.isoformat()
    if category == "units":
        return round(float(item) * rng.choice([1.03, 0.97, 10.0]), 4)
    if category == "contacts":
        return item.replace(".", "-", 1) if "." in item.split("@")[0] else item.replace("@", "1@", 1)
    if category == "csv":
        return {**item, "note": item["note"][:-1] or "x"}
    return item


class GroundTruthVault:
    """Holds hidden truth and per-item levels. Access is explicit and logged."""

    def __init__(self) -> None:
        self._truth: dict[str, Any] = {}
        self._items: dict[str, list[Any]] = {}
        self._levels: dict[str, list[str]] = {}
        self.access_log: list[tuple[str, str]] = []

    def put(self, task_id: str, spec: TaskSpec) -> None:
        self._truth[task_id] = spec.truth
        self._items[task_id] = spec.item_truth
        self._levels[task_id] = spec.item_levels

    def get(self, task_id: str, accessor: str) -> Any:
        self.access_log.append((task_id, accessor))
        return self._truth[task_id]

    def levels(self, task_id: str) -> list[str]:
        return self._levels[task_id]

    def derive_child(self, parent_id: str, child_id: str, category: str, indices: list[int]) -> None:
        items = [self._items[parent_id][i] for i in indices]
        levels = [self._levels[parent_id][i] for i in indices]
        truth = sorted(set(items)) if category == "contacts" else items
        self._truth[child_id] = truth
        self._items[child_id] = items
        self._levels[child_id] = levels
