"""The ingest jobs. Each one: call the API -> parse -> write rows -> record the run."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from prometheus_client import Counter, Gauge

from patchday_common.logging import log_extra

from .client import ApexApiError, ApexClient
from .config import IngestSettings
from .parser import ParseError, parse_bridge, parse_maprotation, parse_predator, parse_servers
from .repository import IngestRepository

log = logging.getLogger("apex-ingest.jobs")

PARSE_ERRORS = Counter("apex_ingest_parse_errors_total", "Payloads we could not parse", ["job", "version"])
ROWS_WRITTEN = Counter("apex_ingest_rows_written_total", "Rows written", ["job", "version"])
JOB_RUNS = Counter("apex_ingest_job_runs_total", "Job runs by outcome", ["job", "status", "version"])
LAST_SUCCESS = Gauge("apex_ingest_last_success_timestamp_seconds", "Unix time of last successful run", ["job"])


def iso_week_bounds(now: datetime) -> tuple[str, datetime, datetime]:
    """('2026-W48', Monday 00:00, next Monday 00:00), all naive UTC."""
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}", monday, monday + timedelta(days=7)


class Jobs:
    def __init__(self, settings: IngestSettings, client: ApexClient, repo: IngestRepository) -> None:
        self.s = settings
        self.client = client
        self.repo = repo
        self.version = settings.app_version
        self.source = "mock" if "mock" in settings.apex_api_base_url or "localhost" in settings.apex_api_base_url else "als"

    def _run(self, job: str, body: Callable[[dict], int]) -> None:
        """Shared bookkeeping: ingest_runs row, metrics, never let one job crash the worker."""
        counters = {"parse_errors": 0}
        before_requests, before_429 = self.client.requests_made, self.client.throttled
        run_id = self.repo.start_run(job, self.version)
        status, error, rows = "succeeded", None, 0
        try:
            rows = body(counters)
            if counters["parse_errors"]:
                status = "partial"
        except Exception as exc:  # noqa: BLE001 - we record and continue
            status, error = "failed", str(exc)[:2000]
            log.exception("job failed", extra=log_extra(job=job))
        finally:
            self.repo.finish_run(
                run_id, status,
                self.client.requests_made - before_requests,
                self.client.throttled - before_429,
                counters["parse_errors"], rows, error,
            )
            JOB_RUNS.labels(job, status, self.version).inc()
            if rows:
                ROWS_WRITTEN.labels(job, self.version).inc(rows)
            if status == "succeeded":
                LAST_SUCCESS.labels(job).set_to_current_time()

    # ------------------------------------------------------------------
    def poll_players(self) -> None:
        def body(counters: dict) -> int:
            rows = 0
            for player in self.repo.players_due(self.s.players_batch_size):
                try:
                    if player["uid"]:
                        payload = self.client.get("bridge", uid=player["uid"], platform=player["platform"])
                    else:
                        payload = self.client.get("bridge", player=player["player_name"], platform=player["platform"])
                    snap = parse_bridge(payload, bad_release=self.s.bad_release)
                    rows += self.repo.save_snapshot(player["id"], snap, self.source, payload)
                except (ParseError, KeyError, TypeError) as exc:
                    counters["parse_errors"] += 1
                    PARSE_ERRORS.labels("players", self.version).inc()
                    log.warning("parse failed", extra=log_extra(player_id=player["id"], error=repr(exc)))
                    self.repo.mark_polled(player["id"])   # don't hot-loop on a broken player
                except ApexApiError as exc:
                    log.warning("api error", extra=log_extra(player_id=player["id"], status=exc.status))
                    if exc.status == 404:
                        self.repo.mark_polled(player["id"])  # unknown name: retry next interval, not next loop
            return rows

        self._run("players", body)

    def poll_predator(self) -> None:
        def body(counters: dict) -> int:
            try:
                rows = parse_predator(self.client.get("predator"))
            except ParseError:
                counters["parse_errors"] += 1
                PARSE_ERRORS.labels("predator", self.version).inc()
                raise
            return self.repo.save_predator(rows)

        self._run("predator", body)

    def poll_maprotation(self) -> None:
        def body(counters: dict) -> int:
            try:
                rows = parse_maprotation(self.client.get("maprotation", version=2))
            except ParseError:
                counters["parse_errors"] += 1
                PARSE_ERRORS.labels("maprotation", self.version).inc()
                raise
            return self.repo.save_maps(rows)

        self._run("maprotation", body)

    def poll_servers(self) -> None:
        def body(counters: dict) -> int:
            try:
                rows = parse_servers(self.client.get("servers"))
            except ParseError:
                counters["parse_errors"] += 1
                PARSE_ERRORS.labels("servers", self.version).inc()
                raise
            return self.repo.save_servers(rows)

        self._run("servers", body)

    def rebuild_leaderboards(self) -> None:
        def body(_: dict) -> int:
            period, start, end = iso_week_bounds(datetime.now(UTC).replace(tzinfo=None))
            total = 0
            for board, column in (("rp", "rank_score"), ("kills", "total_kills"), ("damage", "total_damage")):
                total += self.repo.rebuild_leaderboard(board, column, period, start, end)
                total += self.repo.rebuild_leaderboard(board, column, "all_time", None, None)
            self.repo.delete_old_snapshots(self.s.snapshot_retention_days)
            return total

        self._run("leaderboard", body)
