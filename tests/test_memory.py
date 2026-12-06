import random
import sqlite3

import pytest

from economic_intelligence.compounding import render_compounding_md, run_compounding
from economic_intelligence.contracts import LearningObservation
from economic_intelligence.experiment import Config, World
from economic_intelligence.learning import BetaEstimator
from economic_intelligence.memory import SQLiteEvidenceStore


def _signed(w: World, i: int, ok: bool = True, cap="dates-lite", version="1.0.0", diff="easy", tid=None):
    """A genuine receipt from the world's verifier plus the matching observation."""
    from economic_intelligence.tasks import generate
    rng = random.Random(i)
    spec = generate("dates", diff if diff != "mixed" else "hard", rng)
    task_id = tid or f"t{i}"
    w.vault.put(task_id, spec)
    output = spec.truth if ok else ["1900-01-01"] * len(spec.truth)
    vr = w.verifier.verify("hidden_tests", task_id, "dates", f"exe-{i}", output, len(spec.truth), ["hidden_tests"], rng)
    obs = LearningObservation(observation_id=f"obs-{vr.verification_id}", task_id=task_id, category="dates",
                              difficulty=diff, capability_id=cap, capability_version=version, alternatives=[cap],
                              success=vr.verdict == "pass", verification_id=vr.verification_id,
                              verifier_id=vr.verifier_id, predicted_p=0.5, cost_usd=0.001, latency_ms=10,
                              failure_class=None, router_version="0.1.0", step=i, signature=vr.signature)
    return vr, obs


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "mem.sqlite")


def test_append_and_append_only_enforced(db):
    w = World(0)
    s = SQLiteEvidenceStore(db, w.verifier)
    vr, o = _signed(w, 1)
    assert s.append(o, vr)
    assert not s.append(o.model_copy(update={"signature": "forged"}))   # leaves a rejection row
    assert len(s.observations) == 1 and s.observations[0] == o
    raw = sqlite3.connect(db)
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("UPDATE observations SET success='false'")
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("DELETE FROM observations")
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("DELETE FROM rejections")
    raw.close()
    assert s.verify_chain() and len(s.observations) == 1


def test_forged_unsigned_and_mismatched_rejected(db):
    w = World(0)
    s = SQLiteEvidenceStore(db, w.verifier)
    vr, o = _signed(w, 1, ok=True)
    assert not s.append(o.model_copy(update={"verification_id": "nope"}))           # no receipt
    assert not s.append(o.model_copy(update={"signature": "forged"}), vr)            # signature mismatch
    assert not s.append(o.model_copy(update={"success": False}), vr)                 # verdict mismatch
    forged = vr.model_copy(update={"verdict": "fail"})                               # tampered receipt
    assert not s.append(o.model_copy(update={"success": False}), forged)
    other = World(1)                                                                 # other verifier key
    vr2, o2 = _signed(other, 2)
    assert not s.append(o2, vr2)
    assert s.rejected == 5 and s.stats()["rejections_total"] == 5
    assert s.observations == []
    assert s.append(o, vr)
    assert not s.append(o, vr)                                                       # duplicate replay
    assert len(s.observations) == 1


def test_chain_detects_tampering(db):
    w = World(0)
    s = SQLiteEvidenceStore(db, w.verifier)
    for i in range(5):
        assert s.append(*reversed(_signed(w, i, ok=i % 2 == 0)))
    head = s.head()
    assert s.verify_chain() and s.verify_chain(expected_head=head)
    raw = sqlite3.connect(db)
    raw.execute("DROP TRIGGER observations_no_update")
    raw.execute("UPDATE observations SET success='true' WHERE seq=2")    # attacker flips a failure
    raw.commit()
    raw.close()
    assert not s.verify_chain()


def test_chain_anchor_detects_truncation(db):
    w = World(0)
    s = SQLiteEvidenceStore(db, w.verifier)
    for i in range(4):
        s.append(*reversed(_signed(w, i)))
    head = s.head()
    raw = sqlite3.connect(db)
    raw.execute("DROP TRIGGER observations_no_delete")
    raw.execute("DELETE FROM observations WHERE seq=4")
    raw.commit()
    raw.close()
    assert s.verify_chain()                       # a clean tail cut is invisible to the chain alone
    assert not s.verify_chain(expected_head=head)  # but not to an external anchor


def test_persistence_across_instances_and_keys(db):
    w0 = World(0)
    s1 = SQLiteEvidenceStore(db, w0.verifier, run_id="r1")
    for i in range(3):
        s1.append(*reversed(_signed(w0, i)))
    s1.close()
    w1 = World(1)                                  # next session: different verifier key
    s2 = SQLiteEvidenceStore(db, w1.verifier, run_id="r2")
    assert len(s2.observations) == 3 and s2.verify_chain()
    s2.append(*reversed(_signed(w1, 10)))
    st = s2.stats()
    assert st["observations"] == 4 and st["runs"] == 2 and st["verifier_keys"] == 2 and st["chain_ok"]
    assert s2.reverify_signatures(w0.verifier) == {"ok": 3, "bad": 0, "other_key": 1}
    assert s2.reverify_signatures(w1.verifier) == {"ok": 1, "bad": 0, "other_key": 3}


def test_replay_reproduces_live_estimator(db):
    w = World(0)
    s = SQLiteEvidenceStore(db, w.verifier)
    live = BetaEstimator(gamma=0.97)
    rng = random.Random(3)
    for i in range(40):
        cap = rng.choice(["dates-lite", "dates-standard"])
        diff = rng.choice(["easy", "hard"])
        version = "2.0.0" if i > 25 and cap == "dates-lite" else "1.0.0"
        vr, o = _signed(w, i, ok=rng.random() < 0.7, cap=cap, version=version, diff=diff)
        assert s.append(o, vr)
        live.update(o, None)
    warm = BetaEstimator(gamma=0.97)
    assert s.replay_into(warm) == 40
    a, b = live.snapshot(), warm.snapshot()
    assert a.keys() == b.keys()
    for k in a:
        assert a[k][0] == pytest.approx(b[k][0]) and a[k][1] == pytest.approx(b[k][1]) and a[k][2] == b[k][2]
    cap = w.registry.get("dates-standard").desc
    for diff in ("easy", "hard"):
        ctx = {"category": "dates", "difficulty": diff}
        assert live.estimate(cap, ctx) == pytest.approx(warm.estimate(cap, ctx))


def test_replay_session_decay_and_version_rebase(db):
    w = World(0)
    s1 = SQLiteEvidenceStore(db, w.verifier, run_id="r1")
    for i in range(4):
        s1.append(*reversed(_signed(w, i)))
    s2 = SQLiteEvidenceStore(db, w.verifier, run_id="r2")
    for i in range(4, 6):
        s2.append(*reversed(_signed(w, i)))
    e = BetaEstimator()
    s2.replay_into(e, session_decay=0.5)
    a, b, _ = e.snapshot()[("dates-lite", "dates", "easy")]
    assert a == pytest.approx(4 * 0.25 + 2 * 0.5) and b == 0
    e2 = BetaEstimator(version_discount=0.1)
    s2.replay_into(e2, current_versions={"dates-lite": "9.0.0"})
    a, _, v = e2.snapshot()[("dates-lite", "dates", "easy")]
    assert a == pytest.approx(0.6) and v == "9.0.0"


def test_drop_in_for_executor(db):
    from economic_intelligence.experiment import build_strategy, make_stream
    w = World(0)
    s = SQLiteEvidenceStore(db, w.verifier)
    w.evidence = s
    w.executor.evidence = s
    strat = build_strategy("E-C-learning", w, {})
    cfg = Config()
    for t, sp in make_stream(0, 20, cfg, "mem"):
        w.run(strat, t, sp, 0)
    assert len(s.observations) > 0 and s.rejected == 0 and s.verify_chain()


def test_run_compounding_smoke(tmp_path):
    cfg = Config(seeds=[0, 1])
    res = run_compounding(cfg, log=lambda *a: None, sessions=3, n_per_session=12, early_n=5,
                          out_dir=str(tmp_path / "c"))
    assert set(res["per_session"]) == {"cold", "persistent", "persistent+decay", "A-static-pro"}
    assert res["integrity"]["persistent"]["all_chains_ok"]
    assert res["replayed_observations"]["persistent"].get(1, 0) == 0
    assert res["replayed_observations"]["persistent"][3] > 0
    # session 1 has empty memory: persistent == cold
    assert res["per_session"]["persistent"][1] == res["per_session"]["cold"][1]
    md = render_compounding_md(res)
    assert "| S3 | persistent |" in md
    with pytest.raises(FileExistsError):   # memory files are append-only: never silently reused
        run_compounding(cfg, log=lambda *a: None, sessions=1, n_per_session=2, out_dir=str(tmp_path / "c"))
