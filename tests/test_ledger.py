import pytest

from economic_intelligence.ledger import InsufficientFunds, Ledger, LedgerError


def funded():
    l = Ledger()
    l.fund("p", 1.0, "f")
    return l


def test_reserve_settle_release_reconciles():
    l = funded()
    r = l.reserve("p", "t1", 0.10, "t1:r", "pol")
    l.settle(r.reservation_id, "external:provider:x", 0.03, "x1:s", "pol", "x1")
    l.release(r.reservation_id, "t1:rel")
    assert l.available_usd("p") == pytest.approx(0.97)
    rec = l.reconcile({"x1": 0.03})
    assert rec["ok"], rec["issues"]
    assert rec["external_spend_usd"] == pytest.approx(0.03)


def test_budget_reservation_cannot_exceed_funds():
    l = funded()
    with pytest.raises(InsufficientFunds):
        l.reserve("p", "t", 2.0, "k", "pol")


def test_settlement_cannot_exceed_reservation():
    l = funded()
    r = l.reserve("p", "t", 0.05, "k", "pol")
    with pytest.raises(LedgerError):
        l.settle(r.reservation_id, "external:provider:x", 0.06, "s", "pol", "x")


def test_duplicate_settlement_is_idempotent():
    l = funded()
    r = l.reserve("p", "t", 0.05, "k", "pol")
    e1 = l.settle(r.reservation_id, "external:provider:x", 0.02, "same-key", "pol", "x")
    e2 = l.settle(r.reservation_id, "external:provider:x", 0.02, "same-key", "pol", "x")
    assert e1.transaction_id == e2.transaction_id
    assert l.duplicate_attempts == 1
    assert l.external_spend_usd() == pytest.approx(0.02)


def test_reconcile_detects_missing_receipt_and_open_reservation():
    l = funded()
    r = l.reserve("p", "t", 0.05, "k", "pol")
    l.settle(r.reservation_id, "external:provider:x", 0.02, "s", "pol", "x")
    rec = l.reconcile({})
    assert not rec["ok"]
    assert any("without receipt" in i for i in rec["issues"])
    assert any("open reservations" in i for i in rec["issues"])


def test_internal_transfers_are_not_external_revenue_and_cycles_flagged():
    l = funded()
    l.internal_transfer("a", "b", 0.5, "k1", "t")
    l.internal_transfer("b", "a", 0.5, "k2", "t")
    assert l.external_spend_usd() == 0
    assert l.internal_volume_usd() == pytest.approx(1.0)
    assert l.internal_cycles()


def test_escrow_refund_semantics():
    l = funded()
    r = l.reserve("p", "t", 0.05, "k", "pol")
    e = l.settle(r.reservation_id, "external:provider:x", 0.02, "s", "pol", "x")
    l.release(r.reservation_id, "rel")
    l.refund(e, "refund-x", "p")
    assert l.external_spend_usd() == 0
    assert l.available_usd("p") == pytest.approx(1.0)
