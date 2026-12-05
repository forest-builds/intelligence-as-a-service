import random

import pytest
from pydantic import ValidationError

from economic_intelligence.capabilities import SOLVERS
from economic_intelligence.contracts import LedgerEntry, Pricing, quote_price
from economic_intelligence.experiment import World
from economic_intelligence.tasks import LEVELS, generate, is_correct, observe_features, split, merge


def test_contracts_reject_unknown_fields_and_bad_values():
    with pytest.raises(ValidationError):
        Pricing(price_usd=-1)
    with pytest.raises(ValidationError):
        Pricing(price_usd=1, surprise=True)
    with pytest.raises(ValidationError):
        LedgerEntry(transaction_id="x", source_account="a", dest_account="b", amount_micros=0, tx_type="settle",
                    idempotency_key="k", step=0, authorization_ref="r")


def test_contracts_are_immutable():
    p = Pricing(price_usd=1)
    with pytest.raises(ValidationError):
        p.price_usd = 2


def test_per_item_pricing():
    w = World(0)
    d = w.registry.get("dates-pro").desc
    assert quote_price(d, 5) == pytest.approx(d.pricing.price_usd * 5)


@pytest.mark.parametrize("cat", ["dates", "units", "contacts", "csv"])
def test_pro_solver_correct_and_features_match_truth(cat):
    rng = random.Random(3)
    for lvl in LEVELS:
        for _ in range(30):
            sp = generate(cat, lvl, rng)
            assert observe_features(cat, sp.inputs)["difficulty"] == sp.difficulty
            assert is_correct(cat, SOLVERS[cat]["pro"](sp.inputs), sp.truth)


@pytest.mark.parametrize("cat", ["dates", "units"])
def test_lite_solver_fails_on_hard(cat):
    sp = generate(cat, "hard", random.Random(1))
    assert not is_correct(cat, SOLVERS[cat]["lite"](sp.inputs), sp.truth)


@pytest.mark.parametrize("cat", ["dates", "units", "contacts"])
def test_split_merge_roundtrip(cat):
    sp = generate(cat, "mixed", random.Random(5), n_items=8)
    parts = split(cat, sp.inputs)
    assert parts and len(parts) >= 2
    merged = merge(cat, 8, [(idx, SOLVERS[cat]["pro"](sub)) for sub, idx in parts.values()])
    assert is_correct(cat, merged, sp.truth)


def test_csv_not_decomposable():
    sp = generate("csv", "mixed", random.Random(1))
    assert split("csv", sp.inputs) is None
