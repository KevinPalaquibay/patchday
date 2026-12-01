import math

import pytest

from app.analysis.evaluator import Outcome, consecutive_failures, evaluate, render
from app.domain import Check, IllegalTransition, Status, check_transition, parse_steps
from app.policy.rules import Principal, Role, can_decide_approval, freeze_decision, rollback_needs_approval
from app.domain import Freeze

ERR = Check(1, "error_rate", "q", "lt", 0.01, False, 2)
RATIO = Check(2, "p99", "q", "lt", 1.5, True, 2)


def test_evaluate_absolute():
    assert evaluate(ERR, 0.001).outcome == Outcome.PASS
    assert evaluate(ERR, 0.05).outcome == Outcome.FAIL
    assert evaluate(ERR, None).outcome == Outcome.INCONCLUSIVE
    assert evaluate(ERR, math.nan).outcome == Outcome.INCONCLUSIVE
    assert evaluate(ERR, 0.0, error="connection refused").outcome == Outcome.INCONCLUSIVE


def test_evaluate_ratio():
    assert evaluate(RATIO, 0.12, 0.10).outcome == Outcome.PASS
    assert evaluate(RATIO, 0.9, 0.08).outcome == Outcome.FAIL
    assert evaluate(RATIO, 0.1, None).outcome == Outcome.INCONCLUSIVE


def test_ratio_floor_ignores_tiny_values():
    floored = Check(3, "p99", "q", "lt", 1.5, True, 2, min_observed=0.1)
    assert evaluate(floored, 0.011, 0.005).outcome == Outcome.PASS     # 11ms vs 5ms: noise
    assert evaluate(floored, 0.9, 0.08).outcome == Outcome.FAIL        # 900ms vs 80ms: real


def test_consecutive_failures_ignores_inconclusive():
    P, F, I = Outcome.PASS, Outcome.FAIL, Outcome.INCONCLUSIVE
    assert consecutive_failures([P, F, I, F]) == 2
    assert consecutive_failures([F, F, P]) == 0


def test_render_rejects_injection():
    assert render('x{version="{{version}}"}', "profiles", "abc123") == 'x{version="abc123"}'
    with pytest.raises(ValueError):
        render('x{version="{{version}}"}', "profiles", 'a"} or vector(0) #')


def test_steps_validation():
    assert len(parse_steps('[{"name":"a","weight":10,"hold_s":1},{"name":"b","weight":100}]')) == 2
    with pytest.raises(ValueError):
        parse_steps('[{"name":"a","weight":50},{"name":"b","weight":10}]')
    with pytest.raises(ValueError):
        parse_steps('[{"name":"a","weight":50}]')


def test_state_machine():
    check_transition(Status.QUEUED, Status.IN_PROGRESS)
    with pytest.raises(IllegalTransition):
        check_transition(Status.SUCCEEDED, Status.ROLLING_BACK)
    with pytest.raises(IllegalTransition):
        check_transition(Status.ROLLED_BACK, Status.IN_PROGRESS)


def test_agents_cannot_approve_even_with_admin_role():
    sneaky = Principal("mcp:claude", Role.ADMIN, "ai_agent")
    ok, why = can_decide_approval(sneaky)
    assert not ok and "humans" in why
    assert can_decide_approval(Principal("kevin", Role.ADMIN, "human"))[0]
    assert rollback_needs_approval(Principal("mcp:claude", Role.AGENT, "ai_agent"))
    assert not rollback_needs_approval(Principal("kevin", Role.ADMIN, "human"))


def test_freeze_decision():
    f = Freeze(1, "Finals", "peak", allow_hotfix=True)
    assert freeze_decision([], False).blocked is False
    assert freeze_decision([f], False).blocked is True
    d = freeze_decision([f], True)
    assert not d.blocked and d.needs_override
    strict = Freeze(2, "Lockdown", "audit", allow_hotfix=False)
    assert freeze_decision([strict], True).blocked
