"""Durable, append-only economic memory (SQLite, stdlib only).

`SQLiteEvidenceStore` is a drop-in for `learning.EvidenceStore` (same duck-typed interface:
`register_receipt`, `append`, `observations`, `rejected`) that survives the process, so verified
evidence can compound across runs and sessions.

Guarantees and how they are enforced:
  * Admission. `append()` applies exactly the EvidenceStore rule: the observation must point at a
    registered receipt whose verifier signature checks out, carry that receipt's signature, come
    from the hidden-test verifier, and agree with the receipt's verdict. Anything else is rejected,
    counted (`rejected`), and logged to an append-only `rejections` table.
  * Append-only. SQL triggers ABORT any UPDATE or DELETE on `observations` and `rejections`.
    Observations are never rewritten; staleness is handled at read time (replay), not by editing rows.
  * Tamper evidence. Every row stores `prev_hash` and `row_hash = sha256(prev_hash || canonical row)`.
    `verify_chain()` recomputes the chain. Someone who can drop the triggers can still edit rows, but
    the chain then breaks unless they rewrite every later hash too. Tail truncation or a full chain
    rewrite is detectable only against an external anchor: pass a previously recorded `head()` to
    `verify_chain(expected_head=...)`.

TRUST BOUNDARY (read this). Verifier signing keys are per world (`verifier-key:{seed}` in
experiment.World), so a later session generally cannot re-check an earlier session's HMAC
signatures. Rows are therefore verified ONCE, at ingest, by the verifier that issued them; after that
the hash chain (plus the triggers) is what protects them. Each row records `verifier_kid`, a key
fingerprint (an HMAC of a fixed label, which does not reveal the key), and the full signed receipt,
so a holder of the right key can re-verify later (`reverify_signatures`). Replay trusts the file: anyone
with write access to the file and the ability to recompute the chain from the start can forge history.
A production system would anchor `head()` externally (signed checkpoint / transparency log).

Replay (`replay_into`) warm-starts a BetaEstimator by feeding stored observations oldest -> newest
through `estimator.update`, so the version-discount and forgetting semantics are identical to live
learning. Optional `session_decay` multiplies all counts by that factor at each run boundary and once
more at the end, so evidence from k sessions ago weighs `session_decay**k`. Optional `current_versions`
eagerly discounts evidence about versions that are no longer advertised. Availability (delivery vs.
unavailable) is NOT persisted: it is system-observed, not verifier-signed, so it is relearned per session.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from typing import Callable, Optional

from .contracts import LearningObservation, VerificationReceipt
from .verification import Verifier

GENESIS = "0" * 64

_OBS_FIELDS = list(LearningObservation.model_fields)   # includes schema_version

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS observations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT NOT NULL UNIQUE,
    {", ".join(f"{f} TEXT NOT NULL" for f in _OBS_FIELDS if f != "observation_id")},
    run_id TEXT NOT NULL,
    ingested_at REAL NOT NULL,
    verifier_kid TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    row_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS rejections (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT,
    verification_id TEXT,
    reason TEXT NOT NULL,
    run_id TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS observations_no_update BEFORE UPDATE ON observations
BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS observations_no_delete BEFORE DELETE ON observations
BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS rejections_no_update BEFORE UPDATE ON rejections
BEGIN SELECT RAISE(ABORT, 'rejections are append-only'); END;
CREATE TRIGGER IF NOT EXISTS rejections_no_delete BEFORE DELETE ON rejections
BEGIN SELECT RAISE(ABORT, 'rejections are append-only'); END;
"""

# typed columns stored as JSON text so the round-trip is exact and the hash is canonical
_ROW_COLS = _OBS_FIELDS + ["run_id", "ingested_at", "verifier_kid", "receipt_json"]


def verifier_kid(verifier: Verifier) -> str:
    """Key fingerprint: HMAC of a fixed label under the verifier key. Identifies, does not reveal."""
    return verifier.signer.sign({"purpose": "evidence-store-key-id"})[:16]


def _row_hash(prev_hash: str, content: dict) -> str:
    blob = json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256((prev_hash + blob).encode()).hexdigest()


class SQLiteEvidenceStore:
    def __init__(self, path: str, verifier: Verifier, *, run_id: Optional[str] = None,
                 clock: Callable[[], float] = time.time):
        self.path = path
        self._verifier = verifier
        self._kid = verifier_kid(verifier)
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        self._clock = clock
        self._receipts: dict[str, VerificationReceipt] = {}
        self.rejected: int = 0           # rejections by THIS instance (stats() has the durable total)
        self.accepted: int = 0
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ----------------------------------------------------------- EvidenceStore interface
    def register_receipt(self, receipt: VerificationReceipt) -> None:
        self._receipts[receipt.verification_id] = receipt

    def append(self, obs: LearningObservation, receipt: Optional[VerificationReceipt] = None) -> bool:
        if receipt is not None:
            self.register_receipt(receipt)
        r = self._receipts.get(obs.verification_id)
        reason = None
        if r is None:
            reason = "unknown_receipt"
        elif not self._verifier.check_receipt(r):
            reason = "bad_receipt_signature"
        elif r.signature != obs.signature:
            reason = "signature_mismatch"
        elif r.method != "hidden_tests":
            reason = "not_hidden_tests"
        elif (r.verdict == "pass") != obs.success:
            reason = "verdict_mismatch"
        if reason is not None:
            self._reject(obs, reason)
            return False
        content = {f: getattr(obs, f) for f in _OBS_FIELDS}
        content.update(run_id=self.run_id, ingested_at=self._clock(), verifier_kid=self._kid,
                       receipt_json=r.model_dump_json())
        enc = {k: json.dumps(v, default=str) if k in _OBS_FIELDS else v for k, v in content.items()}
        try:
            with self._conn:   # one transaction: read head, insert
                prev = self._head_hash()
                h = _row_hash(prev, enc)
                cols = _ROW_COLS + ["prev_hash", "row_hash"]
                self._conn.execute(f"INSERT INTO observations ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                                   [enc[c] for c in _ROW_COLS] + [prev, h])
        except sqlite3.IntegrityError:   # duplicate observation_id (replayed submission)
            self._reject(obs, "duplicate_observation")
            return False
        self.accepted += 1
        return True

    @property
    def observations(self) -> list[LearningObservation]:
        """All accepted observations in the file, oldest first (not just this instance's)."""
        return [o for o, _ in self._iter_rows()]

    # ----------------------------------------------------------- integrity
    def _reject(self, obs: LearningObservation, reason: str) -> None:
        self.rejected += 1
        with self._conn:
            self._conn.execute("INSERT INTO rejections (observation_id, verification_id, reason, run_id, at) "
                               "VALUES (?,?,?,?,?)",
                               (obs.observation_id, obs.verification_id, reason, self.run_id, self._clock()))

    def _head_hash(self) -> str:
        row = self._conn.execute("SELECT row_hash FROM observations ORDER BY seq DESC LIMIT 1").fetchone()
        return row[0] if row else GENESIS

    def head(self) -> tuple[int, str]:
        """(row count, last row hash): record this externally to detect truncation or a full rewrite."""
        n = self._conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        return n, self._head_hash()

    def verify_chain(self, expected_head: Optional[tuple[int, str]] = None) -> bool:
        cols = _ROW_COLS + ["prev_hash", "row_hash"]
        prev, n = GENESIS, 0
        for row in self._conn.execute(f"SELECT {','.join(cols)} FROM observations ORDER BY seq"):
            d = dict(zip(cols, row))
            if d["prev_hash"] != prev:
                return False
            if _row_hash(prev, {c: d[c] for c in _ROW_COLS}) != d["row_hash"]:
                return False
            prev, n = d["row_hash"], n + 1
        if expected_head is not None:
            en, eh = expected_head
            if n < en:
                return False
            if en > 0:
                at = self._conn.execute("SELECT row_hash FROM observations ORDER BY seq LIMIT 1 OFFSET ?",
                                        (en - 1,)).fetchone()
                if at is None or at[0] != eh:
                    return False
        return True

    def reverify_signatures(self, verifier: Verifier) -> dict:
        """Re-check stored receipts whose key fingerprint matches `verifier`. Others are out of scope."""
        kid = verifier_kid(verifier)
        ok = bad = skipped = 0
        for o, (rk, rj) in self._iter_rows(extra=True):
            if rk != kid:
                skipped += 1
                continue
            r = VerificationReceipt.model_validate_json(rj)
            if verifier.check_receipt(r) and r.signature == o.signature:
                ok += 1
            else:
                bad += 1
        return {"ok": ok, "bad": bad, "other_key": skipped}

    # ----------------------------------------------------------- reading
    def _iter_rows(self, extra: bool = False):
        cols = _OBS_FIELDS + ["run_id", "verifier_kid", "receipt_json"]
        for row in self._conn.execute(f"SELECT {','.join(cols)} FROM observations ORDER BY seq"):
            d = dict(zip(cols, row))
            o = LearningObservation(**{f: json.loads(d[f]) for f in _OBS_FIELDS})
            yield (o, (d["verifier_kid"], d["receipt_json"])) if extra else (o, d["run_id"])

    def replay_into(self, estimator, *, current_versions: Optional[dict[str, str]] = None,
                    session_decay: float = 1.0) -> int:
        """Warm-start `estimator` (a BetaEstimator) from history, oldest -> newest, via estimator.update.

        session_decay < 1 multiplies all counts at each run boundary and once at the end, so evidence
        from k runs ago weighs session_decay**k (the newest run counts as 1 run ago when a new
        session starts). current_versions (capability_id -> advertised version) eagerly discounts
        stale-version evidence. Returns the number of observations replayed."""
        was_frozen = getattr(estimator, "frozen", False)
        estimator.frozen = False
        n, last_run = 0, None
        try:
            for o, run in self._iter_rows():
                if last_run is not None and run != last_run and session_decay != 1.0:
                    estimator.decay_all(session_decay)
                last_run = run
                estimator.update(o, None)
                n += 1
            if n and session_decay != 1.0:
                estimator.decay_all(session_decay)
            if current_versions:
                estimator.rebase_versions(current_versions)
        finally:
            estimator.frozen = was_frozen
        return n

    def stats(self) -> dict:
        q = lambda sql: self._conn.execute(sql).fetchone()[0]
        return {"observations": q("SELECT COUNT(*) FROM observations"),
                "runs": q("SELECT COUNT(DISTINCT run_id) FROM observations"),
                "verifier_keys": q("SELECT COUNT(DISTINCT verifier_kid) FROM observations"),
                "rejections_total": q("SELECT COUNT(*) FROM rejections"),
                "rejected_this_instance": self.rejected,
                "accepted_this_instance": self.accepted,
                "chain_ok": self.verify_chain(),
                "head": self.head()[1]}

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
