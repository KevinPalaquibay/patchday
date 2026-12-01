"""Wire everything together: API + rollout controller in one process.

Run 2 replicas in Kubernetes: both serve the API, both run a controller.
The claim/heartbeat protocol makes sure each deployment has exactly one driver.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from patchday_common.app_factory import create_app
from patchday_common.db import make_engine, ping

from .analysis.metrics import PrometheusMetrics, StaticMetrics
from .api.auth import TokenAuth
from .api.routes import build_router
from .config import DeployerSettings
from .integrations.traffic import DryRunTraffic
from .notifier import Notifier
from .rollout.engine import Controller, EngineConfig, RolloutEngine
from .store.mysql import MySQLStore

settings = DeployerSettings()
db = make_engine(settings, pool_size=10)
log = logging.getLogger("deployer")


def build_traffic():
    if settings.traffic_mode == "dry-run":
        return DryRunTraffic()
    from .integrations.kube import KubeTraffic

    return KubeTraffic(settings.kube_in_cluster, settings.readiness_timeout_s, settings.min_total_replicas)


def build_metrics():
    if settings.analysis_mode == "always-pass":
        return StaticMetrics(default=0.0)
    return PrometheusMetrics(settings.prometheus_url)


engine = RolloutEngine(
    MySQLStore(db),
    build_traffic(),
    build_metrics(),
    EngineConfig(
        controller_id=settings.controller_id,
        eval_interval_s=settings.eval_interval_s,
        lease_s=settings.lease_s,
        stale_after_s=settings.stale_after_s,
        approval_timeout_s=settings.approval_timeout_s,
        inconclusive_grace_s=settings.inconclusive_grace_s,
        tick_s=settings.tick_s,
        max_concurrent=settings.max_concurrent,
    ),
    on_finished=Notifier(settings, db),
)
controller = Controller(engine, poll_s=settings.tick_s)


@asynccontextmanager
async def lifespan(_app):
    if settings.run_engine:
        controller.start()
        log.info("rollout controller %s started (traffic=%s, analysis=%s)", settings.controller_id, settings.traffic_mode, settings.analysis_mode)
    yield
    controller.stop()


app = create_app(settings, "PatchDay deployer", readiness_check=lambda: ping(db), lifespan=lifespan)
app.include_router(build_router(db, TokenAuth(settings.token_table())))
