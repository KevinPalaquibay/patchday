"""Engine behaviour, one test per use case in the README."""

from datetime import timedelta

from app.domain import Freeze, Status
from app.rollout.engine import EngineConfig, RolloutEngine
from conftest import P99, make_deployment, run


def test_clean_release_without_approval(engine, store, traffic, clock):
    store.add(make_deployment(requires_approval=False))
    dep = run(engine, store, clock)
    assert dep.status == Status.SUCCEEDED
    weights = [c[2] for c in traffic.calls if c[0] == "weight"]
    assert weights == [10, 50, 100]
    assert ("promote", 1) in traffic.calls
    assert engine.finished == [(1, "succeeded")]
    assert store.locks == {}, "lock must be released"


def test_bad_release_rolls_back_at_10_percent(engine, store, traffic, metrics, clock):
    metrics.default = 0.08  # 8% errors
    store.add(make_deployment(requires_approval=False))
    dep = run(engine, store, clock)
    assert dep.status == Status.ROLLED_BACK
    assert "drop-in" in dep.rollback_reason and "error_rate" in dep.rollback_reason
    assert [c[2] for c in traffic.calls if c[0] == "weight"] == [10], "never went past 10%"
    assert ("rollback", 1) in traffic.calls
    assert engine.finished == [(1, "rolled_back")]


def test_one_bad_sample_is_not_enough(engine, store, metrics, clock):
    """failure_limit=2: a single spike doesn't roll back."""
    samples = iter([0.5] + [0.001] * 500)
    metrics.query = lambda q: next(samples)
    store.add(make_deployment(requires_approval=False))
    assert run(engine, store, clock).status == Status.SUCCEEDED


def test_slow_release_caught_by_baseline_ratio(store, traffic, clock):
    from app.analysis.metrics import StaticMetrics

    # canary p99 900ms vs stable 80ms
    metrics = StaticMetrics(default=0.0)
    metrics.query = lambda q: 0.9 if 'version="v1"' in q else 0.08
    eng = RolloutEngine(store, traffic, metrics, EngineConfig(controller_id="ctl-a"), clock=clock)
    store.add(make_deployment(requires_approval=False, checks=(P99,)))
    dep = run(eng, store, clock)
    assert dep.status == Status.ROLLED_BACK
    assert "11.25x" in dep.rollback_reason


def test_no_data_never_promotes(engine, store, metrics, clock):
    metrics.default = None  # Prometheus returns nothing
    store.add(make_deployment(requires_approval=False))
    dep = run(engine, store, clock)
    assert dep.status == Status.ROLLED_BACK
    assert "could not verify health" in dep.rollback_reason


def test_prod_waits_for_human_approval_then_continues(engine, store, traffic, clock):
    store.add(make_deployment(requires_approval=True))
    dep = run(engine, store, clock, until=lambda d: d.status == Status.AWAITING_APPROVAL)
    assert dep.status == Status.AWAITING_APPROVAL and dep.current_weight == 10
    approval = next(a for a in store.approvals if a.approval_type == "promotion")
    store.decide(approval.id, "approved", by="kevin")
    dep = run(engine, store, clock)
    assert dep.status == Status.SUCCEEDED


def test_rejected_approval_rolls_back(engine, store, clock):
    store.add(make_deployment(requires_approval=True))
    run(engine, store, clock, until=lambda d: d.status == Status.AWAITING_APPROVAL)
    approval = next(a for a in store.approvals if a.approval_type == "promotion")
    store.decide(approval.id, "rejected", by="kevin", comment="leaderboard looks off")
    dep = run(engine, store, clock)
    assert dep.status == Status.ROLLED_BACK
    assert "leaderboard looks off" in dep.rollback_reason


def test_canary_still_watched_while_waiting_for_approval(engine, store, metrics, clock):
    store.add(make_deployment(requires_approval=True))
    run(engine, store, clock, until=lambda d: d.status == Status.AWAITING_APPROVAL)
    metrics.default = 0.2  # canary degrades while nobody is looking
    dep = run(engine, store, clock)
    assert dep.status == Status.ROLLED_BACK


def test_freeze_blocks_normal_deploy(engine, store, clock):
    store.freezes.append((Freeze(1, "Pro tournament weekend", "peak traffic", True), 2, clock.now, clock.now + timedelta(days=1)))
    store.add(make_deployment(requires_approval=False))
    dep = run(engine, store, clock, ticks=20)
    assert dep.status == Status.QUEUED
    assert "deployment.waiting" in store.actions()


def test_hotfix_during_freeze_needs_override(engine, store, clock):
    store.freezes.append((Freeze(1, "Pro tournament weekend", "peak traffic", True), 2, clock.now, clock.now + timedelta(days=1)))
    store.add(make_deployment(requires_approval=False, hotfix=True))
    dep = run(engine, store, clock, ticks=5)
    assert dep.status == Status.QUEUED
    override = next(a for a in store.approvals if a.approval_type == "freeze_override")
    store.decide(override.id, "approved")
    assert run(engine, store, clock).status == Status.SUCCEEDED


def test_second_deploy_waits_for_lock(engine, store, clock):
    store.add(make_deployment(dep_id=1, requires_approval=False))
    store.add(make_deployment(dep_id=2, requires_approval=False))
    store.claim("ctl-a", 90, 10)
    engine.tick(1)
    engine.tick(2)
    assert store.load(1).status == Status.IN_PROGRESS
    assert store.load(2).status == Status.QUEUED
    run(engine, store, clock, dep_id=1)
    assert run(engine, store, clock, dep_id=2).status == Status.SUCCEEDED


def test_crash_recovery_another_controller_takes_over(store, traffic, metrics, clock):
    a = RolloutEngine(store, traffic, metrics, EngineConfig(controller_id="ctl-a"), clock=clock)
    b = RolloutEngine(store, traffic, metrics, EngineConfig(controller_id="ctl-b"), clock=clock)
    store.add(make_deployment(requires_approval=False))
    run(a, store, clock, until=lambda d: d.current_step == 1)  # ctl-a gets to 50%... then "dies"

    assert store.claim("ctl-b", 90, 10) == [], "owner is still fresh"
    clock.advance(120)                                       # heartbeat goes stale
    assert store.claim("ctl-b", 90, 10) == [1]
    dep = run(b, store, clock)
    assert dep.status == Status.SUCCEEDED

    # The old owner wakes up and must NOT keep driving
    import pytest

    from app.rollout.engine import LostOwnership

    store.deployments[1].status = Status.IN_PROGRESS  # pretend it's still running
    with pytest.raises(LostOwnership):
        a.tick(1)


def test_manual_rollback_request(engine, store, clock):
    store.add(make_deployment(requires_approval=False))
    dep = run(engine, store, clock, until=lambda d: d.current_weight == 10)
    req = store.create_approval(dep, "rollback", None, "mcp:claude")
    assert run(engine, store, clock, ticks=3).status != Status.ROLLED_BACK, "agent request alone does nothing"
    store.decide(req.id, "approved", by="kevin")
    dep = run(engine, store, clock)
    assert dep.status == Status.ROLLED_BACK
    assert "mcp:claude" in dep.rollback_reason and "kevin" in dep.rollback_reason


def test_stale_row_version_is_refused(store, clock):
    store.add(make_deployment())
    a, b = store.load(1), store.load(1)
    assert store.transition(a, Status.IN_PROGRESS)
    assert not store.transition(b, Status.CANCELLED), "b read an old version"


def test_resumes_when_step_passed_but_advance_was_lost(engine, store, clock):
    store.add(make_deployment(requires_approval=False))
    run(engine, store, clock, until=lambda d: d.current_weight == 10)
    store.steps[(1, 0)].status = "passed"     # simulate: set_step succeeded, transition didn't
    dep = run(engine, store, clock)
    assert dep.status == Status.SUCCEEDED


def test_rollback_expires_pending_approvals_and_reports_live_weight(store, traffic, metrics, clock):
    from app.rollout.engine import EngineConfig, RolloutEngine

    seen = []
    eng = RolloutEngine(store, traffic, metrics, EngineConfig(controller_id="ctl-a"), clock=clock,
                        on_finished=lambda d, outcome, diag: seen.append((outcome, diag)))
    store.add(make_deployment(requires_approval=True))
    run(eng, store, clock, until=lambda d: d.status == Status.AWAITING_APPROVAL)   # canary at 10%, waiting before mid-game
    req = store.create_approval(store.load(1), "rollback", None, "mcp:claude")
    store.decide(req.id, "approved", by="kevin")
    dep = run(eng, store, clock)
    assert dep.status == Status.ROLLED_BACK
    promotion = next(a for a in store.approvals if a.approval_type == "promotion")
    assert promotion.decision == "expired", "a finished deployment must not leave approvals pending"
    outcome, diag = seen[-1]
    assert outcome == "rolled_back"
    assert diag["weight_at_rollback"] == 10 and diag["step_at_rollback"] == "drop-in"   # not mid-game/50%
