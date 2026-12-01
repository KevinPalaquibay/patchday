import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analysis.metrics import StaticMetrics  # noqa: E402
from app.domain import Check, Deployment, Status, Step  # noqa: E402
from app.integrations.traffic import DryRunTraffic  # noqa: E402
from app.rollout.engine import EngineConfig, RolloutEngine  # noqa: E402
from app.store.memory import MemoryStore  # noqa: E402


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 28, 12, 0, 0)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


ERROR_RATE = Check(1, "error_rate", 'sum(rate(x{service="{{service}}",version="{{version}}"}[2m]))', "lt", 0.01, False, 2)
P99 = Check(2, "p99_latency_ratio", 'p99{service="{{service}}",version="{{version}}"}', "lt", 1.5, True, 2)

STEPS = [Step("drop-in", 10, 120), Step("mid-game", 50, 300, approval=True), Step("champion", 100, 0)]


def make_deployment(dep_id=1, requires_approval=True, strategy="canary", checks=(ERROR_RATE,), hotfix=False, service_id=1):
    return Deployment(
        id=dep_id, release_id=dep_id, service_id=service_id, service_name="profiles", environment_id=2,
        environment_name="prod", namespace="patchday-prod", requires_approval=requires_approval,
        version=f"v{dep_id}", image=f"patchday/profiles:v{dep_id}", strategy=strategy, status=Status.QUEUED,
        current_step=0, current_weight=0, is_hotfix=hotfix, row_version=0, steps=list(STEPS), checks=list(checks),
        triggered_by="github-actions",
    )


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return MemoryStore(clock=clock)


@pytest.fixture
def traffic():
    return DryRunTraffic()


@pytest.fixture
def metrics():
    return StaticMetrics(default=0.001)  # healthy by default


@pytest.fixture
def engine(store, traffic, metrics, clock):
    finished = []
    eng = RolloutEngine(
        store, traffic, metrics,
        EngineConfig(controller_id="ctl-a", eval_interval_s=30, inconclusive_grace_s=120),
        clock=clock, on_finished=lambda d, outcome, logs: finished.append((d.id, outcome)),
    )
    eng.finished = finished
    return eng


def run(engine, store, clock, dep_id=1, ticks=200, step_s=15, until=None):
    """Claim + tick with simulated time until terminal (or `until(dep)` is true)."""
    store.claim(engine.cfg.controller_id, engine.cfg.stale_after_s, 10)
    dep = store.load(dep_id)
    for _ in range(ticks):
        dep = engine.tick(dep_id)
        dep = store.load(dep_id)
        if dep.terminal or (until and until(dep)):
            return dep
        clock.advance(step_s)
    return dep
