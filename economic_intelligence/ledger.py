"""Double-entry ledger with reservations, idempotent settlement and reconciliation.

Every entry moves an integer number of micro-units from a source account to a
destination account, so the global sum of balances stays zero by construction.
That alone proves nothing, so reconciliation also checks the ledger against an
independent record (execution and verification receipts):

  * every settlement is matched by exactly one receipt of equal amount,
  * no reservation is left open,
  * no principal spent more than the budget it reserved,
  * internal transfers are excluded from consolidated external spend, so an
    internal payment never shows up as revenue,
  * cycles of internal transfers within a task are flagged (a circular-payment pattern).

Account namespaces:
  external:funding            principal funding source (outside the consolidated entity)
  principal:<id>:available    spendable budget
  principal:<id>:reserved     committed but not yet settled
  external:provider:<pid>     third-party sellers (consolidated external spend)
  external:verifier:<vid>     verification services (external spend)
  internal:agent:<aid>        agents inside the principal's own organisation
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from .contracts import LedgerEntry

MICRO = 1_000_000


def to_micros(usd: float) -> int:
    return int(round(usd * MICRO))


class LedgerError(Exception):
    pass


class InsufficientFunds(LedgerError):
    pass


@dataclass
class Reservation:
    reservation_id: str
    principal: str
    task_id: str
    amount: int
    settled: int = 0
    open: bool = True


class Ledger:
    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []
        self.balances: dict[str, int] = defaultdict(int)
        self.reservations: dict[str, Reservation] = {}
        self._idem: dict[str, LedgerEntry] = {}
        self.duplicate_attempts = 0
        self.step = 0

    # ---------------------------------------------------------------- primitives
    def _post(self, src: str, dst: str, amount: int, tx_type: str, key: str, auth: str, *,
              task_id=None, execution_id=None, reservation_id=None) -> LedgerEntry:
        if key in self._idem:
            self.duplicate_attempts += 1
            return self._idem[key]
        if amount <= 0:
            raise LedgerError("amount must be positive")
        e = LedgerEntry(transaction_id="tx-" + uuid.uuid4().hex[:12], source_account=src, dest_account=dst,
                        amount_micros=amount, tx_type=tx_type, task_id=task_id, execution_id=execution_id,
                        reservation_id=reservation_id, idempotency_key=key, step=self.step,
                        authorization_ref=auth)
        self.balances[src] -= amount
        self.balances[dst] += amount
        self.entries.append(e)
        self._idem[key] = e
        self.step += 1
        return e

    @staticmethod
    def avail(principal: str) -> str:
        return f"principal:{principal}:available"

    @staticmethod
    def reserved(principal: str) -> str:
        return f"principal:{principal}:reserved"

    # ---------------------------------------------------------------- operations
    def fund(self, principal: str, usd: float, key: str) -> None:
        self._post("external:funding", self.avail(principal), to_micros(usd), "funding", key, "principal")

    def available_usd(self, principal: str) -> float:
        return self.balances[self.avail(principal)] / MICRO

    def reserve(self, principal: str, task_id: str, usd: float, key: str, auth: str) -> Reservation:
        amt = to_micros(usd)
        if key in self._idem:
            self.duplicate_attempts += 1
            return self.reservations[self._idem[key].reservation_id]
        if self.balances[self.avail(principal)] < amt:
            raise InsufficientFunds(f"{principal} cannot reserve {usd:.6f}")
        rid = "res-" + uuid.uuid4().hex[:10]
        self.reservations[rid] = Reservation(rid, principal, task_id, amt)
        self._post(self.avail(principal), self.reserved(principal), amt, "reserve", key, auth,
                   task_id=task_id, reservation_id=rid)
        return self.reservations[rid]

    def settle(self, rid: str, payee: str, usd: float, key: str, auth: str, execution_id: str) -> Optional[LedgerEntry]:
        """Pay a payee out of a reservation. Duplicate keys never pay twice."""
        if key in self._idem:
            self.duplicate_attempts += 1
            return self._idem[key]
        r = self.reservations[rid]
        amt = to_micros(usd)
        if amt == 0:
            return None
        if not r.open or r.settled + amt > r.amount:
            raise LedgerError(f"settlement {usd} exceeds reservation {rid}")
        r.settled += amt
        return self._post(self.reserved(r.principal), payee, amt, "settle", key, auth,
                          task_id=r.task_id, execution_id=execution_id, reservation_id=rid)

    def release(self, rid: str, key: str) -> None:
        r = self.reservations[rid]
        if not r.open:
            return
        rem = r.amount - r.settled
        r.open = False
        if rem > 0:
            self._post(self.reserved(r.principal), self.avail(r.principal), rem, "release", key, "system",
                       task_id=r.task_id, reservation_id=rid)

    def refund(self, entry: LedgerEntry, key: str, principal: str) -> LedgerEntry:
        return self._post(entry.dest_account, self.avail(principal), entry.amount_micros, "refund", key,
                          "escrow-terms", task_id=entry.task_id, execution_id=entry.execution_id)

    def internal_transfer(self, src_agent: str, dst_agent: str, usd: float, key: str, task_id: str) -> LedgerEntry:
        return self._post(f"internal:agent:{src_agent}", f"internal:agent:{dst_agent}", to_micros(usd),
                          "internal_transfer", key, "internal-transfer-pricing", task_id=task_id)

    # ---------------------------------------------------------------- reporting
    def external_spend_usd(self) -> float:
        """Consolidated spend leaving the principal's entity: settlements minus refunds to external accounts."""
        total = 0
        for e in self.entries:
            if e.tx_type == "settle" and e.dest_account.startswith("external:"):
                total += e.amount_micros
            if e.tx_type == "refund" and e.source_account.startswith("external:"):
                total -= e.amount_micros
        return total / MICRO

    def internal_volume_usd(self) -> float:
        return sum(e.amount_micros for e in self.entries if e.tx_type == "internal_transfer") / MICRO

    def reconcile(self, receipt_costs: dict[str, float]) -> dict:
        """receipt_costs: execution_or_verification_id -> cost recorded independently by the executor."""
        issues: list[str] = []
        if sum(self.balances.values()) != 0:
            issues.append("double-entry imbalance")
        recomputed: dict[str, int] = defaultdict(int)
        for e in self.entries:
            recomputed[e.source_account] -= e.amount_micros
            recomputed[e.dest_account] += e.amount_micros
        if any(recomputed[k] != v for k, v in self.balances.items()):
            issues.append("cached balances diverge from entries")
        settled: dict[str, int] = defaultdict(int)
        for e in self.entries:
            if e.tx_type == "settle":
                settled[e.execution_id] += e.amount_micros
        for xid, cost in receipt_costs.items():
            if to_micros(cost) != settled.get(xid, 0):
                issues.append(f"receipt/ledger mismatch for {xid}")
        for xid in settled:
            if xid not in receipt_costs:
                issues.append(f"settlement without receipt {xid}")
        open_res = [r.reservation_id for r in self.reservations.values() if r.open]
        if open_res:
            issues.append(f"{len(open_res)} open reservations")
        for acct, bal in self.balances.items():
            if acct.endswith(":available") and bal < 0:
                issues.append(f"negative balance {acct}")
        cycles = self.internal_cycles()
        return {"ok": not issues, "issues": issues[:20], "n_entries": len(self.entries),
                "external_spend_usd": round(self.external_spend_usd(), 6),
                "internal_transfer_volume_usd": round(self.internal_volume_usd(), 6),
                "duplicate_settlement_attempts_blocked": self.duplicate_attempts,
                "internal_payment_cycles": cycles}

    def internal_cycles(self) -> list[list[str]]:
        """Detect directed cycles among internal transfers per task (possible circular-payment pattern)."""
        by_task: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        for e in self.entries:
            if e.tx_type == "internal_transfer":
                by_task[e.task_id][e.source_account].add(e.dest_account)
        found = []
        for task, g in by_task.items():
            color: dict[str, int] = {}

            def dfs(u, path):
                color[u] = 1
                for v in g.get(u, ()):
                    if color.get(v) == 1:
                        found.append(path[path.index(v):] + [v] if v in path else [u, v])
                    elif color.get(v) is None:
                        dfs(v, path + [v])
                color[u] = 2
            for n in list(g):
                if n not in color:
                    dfs(n, [n])
        return found
