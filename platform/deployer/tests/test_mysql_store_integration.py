"""Runs the real engine against the real MySQL schema (CI provides MySQL).

    PATCHDAY_IT_MYSQL=1 MYSQL_HOST=127.0.0.1 MYSQL_ROOT_PASSWORD=... pytest tests/test_mysql_store_integration.py
Requires: python tools/migrate.py all  (CI does this first)
"""

import json
import os
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(not os.environ.get("PATCHDAY_IT_MYSQL"), reason="set PATCHDAY_IT_MYSQL=1 to run against MySQL")


@pytest.fixture(scope="module")
def db():
    from sqlalchemy import create_engine

    url = (
        f"mysql+pymysql://root:{os.environ.get('MYSQL_ROOT_PASSWORD', 'devpass')}"
        f"@{os.environ.get('MYSQL_HOST', '127.0.0.1')}:{os.environ.get('MYSQL_PORT', '3306')}/patchday_platform"
    )
    engine = create_engine(url, future=True)
    # The platform has no seeded services: register the example app's, like `make register` does.
    import yaml

    from app.registry_store import register_service

    with engine.begin() as conn:
        for path in sorted(REPO.glob("apps/*/services/*/service.yaml")):
            spec = yaml.safe_load(path.read_text())
            if spec.get("rollout", True):
                register_service(conn, spec)
    return engine


def new_deployment(db, service="profiles", env="staging", plan=None):
    from sqlalchemy import text

    plan = plan or [{"name": "drop-in", "weight": 25, "hold_s": 30}, {"name": "champion", "weight": 100, "hold_s": 0}]
    version = uuid.uuid4().hex[:10]
    with db.begin() as conn:
        svc = conn.execute(text("SELECT id FROM services WHERE name=:n"), {"n": service}).scalar_one()
        env_id = conn.execute(text("SELECT id FROM environments WHERE name=:n"), {"n": env}).scalar_one()
        rel = conn.execute(
            text("INSERT INTO releases (service_id, version, image, commit_sha, author) VALUES (:s,:v,:i,:c,'it')"),
            {"s": svc, "v": version, "i": f"patchday/{service}:{version}", "c": "a" * 40},
        ).lastrowid
        dep = conn.execute(
            text("""INSERT INTO deployments (release_id, environment_id, trigger_source, triggered_by, plan_json)
                    VALUES (:r, :e, 'api', 'it', :p)"""),
            {"r": rel, "e": env_id, "p": json.dumps(plan)},
        ).lastrowid
    return dep


def make_engine(db, metrics_value=0.001, controller="it-ctl"):
    from conftest import Clock

    from app.analysis.metrics import StaticMetrics
    from app.integrations.traffic import DryRunTraffic
    from app.rollout.engine import EngineConfig, RolloutEngine
    from app.store.mysql import MySQLStore

    store = MySQLStore(db)
    clock = Clock()
    eng = RolloutEngine(store, DryRunTraffic(), StaticMetrics(default=metrics_value),
                        EngineConfig(controller_id=controller, eval_interval_s=10, inconclusive_grace_s=60), clock=clock)
    return eng, store, clock


def drive(eng, store, clock, dep_id, ticks=100):
    assert dep_id in store.claim(eng.cfg.controller_id, 90, 50)
    for _ in range(ticks):
        dep = eng.tick(dep_id)
        if dep.terminal:
            return store.load(dep_id)
        clock.advance(10)
    return store.load(dep_id)


def test_full_rollout_succeeds(db):
    eng, store, clock = make_engine(db)
    dep_id = new_deployment(db)
    dep = drive(eng, store, clock, dep_id)
    assert dep.status == "succeeded"


def test_bad_metrics_roll_back_and_record_evidence(db):
    from sqlalchemy import text

    eng, store, clock = make_engine(db, metrics_value=0.5)
    dep_id = new_deployment(db, service="leaderboard")
    dep = drive(eng, store, clock, dep_id)
    assert dep.status == "rolled_back"
    with db.connect() as conn:
        outcomes = conn.execute(
            text("""SELECT r.outcome FROM analysis_results r JOIN deployment_steps s ON s.id=r.deployment_step_id
                    WHERE s.deployment_id=:d"""), {"d": dep_id}).scalars().all()
        assert "fail" in outcomes
        actions = conn.execute(text("SELECT action FROM audit_events WHERE deployment_id=:d"), {"d": dep_id}).scalars().all()
        assert "rollback.started" in actions and "rollback.completed" in actions
        assert conn.execute(text("SELECT COUNT(*) FROM deploy_locks WHERE deployment_id=:d"), {"d": dep_id}).scalar() == 0


def test_lock_is_exclusive_until_expired(db):
    eng, store, _ = make_engine(db)
    a = store.load(new_deployment(db, service="leaderboard"))
    b = store.load(new_deployment(db, service="leaderboard"))
    assert store.acquire_lock(a, "ctl-1", 60)
    assert not store.acquire_lock(b, "ctl-2", 60), "must not steal a live lock"
    assert store.acquire_lock(a, "ctl-1", 60), "re-acquiring your own lock is fine"
    store.release_lock(a)
    assert store.acquire_lock(b, "ctl-2", 60)
    store.release_lock(b)


def test_optimistic_locking(db):
    from app.domain import Status

    _, store, _ = make_engine(db)
    dep_id = new_deployment(db, service="apex-ingest")
    first, second = store.load(dep_id), store.load(dep_id)
    assert store.transition(first, Status.IN_PROGRESS, current_step=0)
    assert not store.transition(second, Status.CANCELLED)


def test_reregistering_is_idempotent_and_disables_removed_checks(db):
    from sqlalchemy import text

    from app.registry_store import register_service

    spec = {"name": "it-temp", "app": "it", "kind": "worker", "extra_checks": [
        {"metric": "custom", "promql": 'x{version="{{version}}"}', "comparator": "lt", "threshold": 1}]}
    with db.begin() as conn:
        register_service(conn, spec)
        register_service(conn, {**spec, "extra_checks": []})
        enabled = conn.execute(text(
            """SELECT c.metric_name FROM analysis_checks c JOIN rollout_policies p ON p.id = c.policy_id
               JOIN services s ON s.id = p.service_id WHERE s.name = 'it-temp' AND c.enabled""")).scalars().all()
    assert "custom" not in enabled and "pod_restarts" in enabled


def test_dora_view_query_runs(db):
    from sqlalchemy import text

    with db.connect() as conn:
        conn.execute(text("SELECT * FROM v_dora_daily LIMIT 5")).all()
