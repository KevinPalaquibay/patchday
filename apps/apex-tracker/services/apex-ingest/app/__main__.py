"""apex-ingest worker: a small scheduler loop.

Runs as a single-replica Deployment. (Two replicas would double the API calls
against a shared 5 req/s budget; if you ever scale it, add leader election
using the same lease pattern as the deployer's deploy_locks table.)
"""

import logging
import signal
import time

from prometheus_client import start_http_server

from patchday_common.db import make_engine
from patchday_common.logging import configure_logging

from .client import ApexClient
from .config import IngestSettings
from .jobs import Jobs
from .repository import IngestRepository

running = True


def _stop(*_: object) -> None:
    global running
    running = False   # finish the current job, then exit (Kubernetes sends SIGTERM)


def main() -> None:
    settings = IngestSettings()
    configure_logging(settings.service_name, settings.app_version, settings.log_level)
    log = logging.getLogger("apex-ingest")
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    start_http_server(settings.metrics_port)
    client = ApexClient(
        settings.apex_api_base_url, settings.apex_api_key, settings.app_version,
        settings.requests_per_second, settings.max_retries, settings.request_timeout_s, settings.bad_release,
    )
    jobs = Jobs(settings, client, IngestRepository(make_engine(settings, pool_size=2)))

    schedule = [
        (settings.players_every_s, jobs.poll_players),
        (settings.predator_every_s, jobs.poll_predator),
        (settings.maprotation_every_s, jobs.poll_maprotation),
        (settings.servers_every_s, jobs.poll_servers),
        (settings.leaderboard_every_s, jobs.rebuild_leaderboards),
    ]
    next_run = [0.0] * len(schedule)
    log.info("apex-ingest started", extra={"extra_fields": {"base_url": settings.apex_api_base_url, "bad_release": settings.bad_release}})

    while running:
        now = time.monotonic()
        for i, (every, job) in enumerate(schedule):
            if running and now >= next_run[i]:
                job()
                next_run[i] = time.monotonic() + every
        time.sleep(1)
    client.close()
    log.info("apex-ingest stopped")


if __name__ == "__main__":
    main()
