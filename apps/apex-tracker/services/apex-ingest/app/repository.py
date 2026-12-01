"""All SQL for apex-ingest. Plain SQL via SQLAlchemy text() so every query is visible."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TypeVar

from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from .parser import MapRow, PlayerSnapshot, PredatorRow, ServerRow


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


T = TypeVar("T")
DEADLOCK, LOCK_WAIT_TIMEOUT = 1213, 1205


def retry_on_deadlock(fn: Callable[[], T], attempts: int = 3, sleep=time.sleep) -> T:
    """MySQL picks a 'victim' when two transactions lock rows in opposite order.
    The victim's work was rolled back, so running it again is safe."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except OperationalError as exc:
            code = exc.orig.args[0] if exc.orig is not None and exc.orig.args else None
            if code not in (DEADLOCK, LOCK_WAIT_TIMEOUT) or attempt == attempts:
                raise
            sleep(0.2 * attempt)
    raise AssertionError("unreachable")


class IngestRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # ---- players ------------------------------------------------------
    def players_due(self, limit: int) -> list[dict]:
        sql = text(
            """SELECT id, platform, uid, player_name
               FROM players
               WHERE is_active = TRUE
                 AND (last_polled_at IS NULL
                      OR last_polled_at < UTC_TIMESTAMP(3) - INTERVAL poll_interval_s SECOND)
               ORDER BY last_polled_at IS NOT NULL, last_polled_at
               LIMIT :limit"""
        )
        with self.engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(sql, {"limit": limit})]

    def mark_polled(self, player_id: int) -> None:
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE players SET last_polled_at = UTC_TIMESTAMP(3) WHERE id = :id"), {"id": player_id})

    def save_snapshot(self, player_id: int, snap: PlayerSnapshot, source: str, raw: dict) -> int:
        now = utcnow()
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE players SET uid = :uid, last_polled_at = :now WHERE id = :id AND (uid IS NULL OR uid = :uid)"),
                {"uid": snap.uid, "now": now, "id": player_id},
            )
            result = conn.execute(
                text(
                    """INSERT IGNORE INTO player_stat_snapshots
                       (player_id, captured_at, source, account_level, rank_name, rank_division, rank_score,
                        total_kills, total_damage, total_wins, selected_legend, is_online, raw_payload)
                       VALUES (:player_id, :captured_at, :source, :level, :rank_name, :rank_div, :rank_score,
                               :kills, :damage, :wins, :legend, :online, :raw)"""
                ),
                {
                    "player_id": player_id, "captured_at": now, "source": source,
                    "level": snap.account_level, "rank_name": snap.rank_name, "rank_div": snap.rank_division,
                    "rank_score": snap.rank_score, "kills": snap.total_kills, "damage": snap.total_damage,
                    "wins": snap.total_wins, "legend": snap.selected_legend, "online": snap.is_online,
                    "raw": json.dumps(raw),
                },
            )
            if result.rowcount == 0:
                return 0      # another writer already stored this player's snapshot for this minute
            snapshot_id = result.lastrowid
            if snap.legends:
                conn.execute(
                    text(
                        """INSERT INTO legend_stat_snapshots (snapshot_id, legend_name, stat_key, stat_value)
                           VALUES (:sid, :legend, :key, :value)
                           ON DUPLICATE KEY UPDATE stat_value = VALUES(stat_value)"""
                    ),
                    [{"sid": snapshot_id, "legend": l.legend_name, "key": l.stat_key, "value": l.stat_value} for l in snap.legends],
                )
        return 1 + len(snap.legends)

    # ---- world data ----------------------------------------------------
    def save_predator(self, rows: list[PredatorRow]) -> int:
        now = utcnow()
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT IGNORE INTO predator_thresholds (captured_at, platform, ranked_mode, points_needed, masters_count)
                       VALUES (:now, :platform, :mode, :points, :masters)"""
                ),
                [{"now": now, "platform": r.platform, "mode": r.ranked_mode, "points": r.points_needed, "masters": r.masters_count} for r in rows],
            )
        return len(rows)   # (rows skipped by INSERT IGNORE are duplicates from a second writer)

    def save_maps(self, rows: list[MapRow]) -> int:
        now = utcnow()
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT IGNORE INTO map_rotations (captured_at, game_mode, current_map, current_ends_at, next_map, next_starts_at)
                       VALUES (:now, :mode, :cur, :cur_end, :nxt, :nxt_start)"""
                ),
                [{"now": now, "mode": r.game_mode, "cur": r.current_map, "cur_end": r.current_ends_at,
                  "nxt": r.next_map, "nxt_start": r.next_starts_at} for r in rows],
            )
        return len(rows)

    def save_servers(self, rows: list[ServerRow]) -> int:
        if not rows:
            return 0
        now = utcnow()
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT IGNORE INTO server_status_checks (captured_at, service_name, region, status, response_ms)
                       VALUES (:now, :svc, :region, :status, :ms)"""
                ),
                [{"now": now, "svc": r.service_name, "region": r.region, "status": r.status, "ms": r.response_ms} for r in rows],
            )
        return len(rows)

    # ---- leaderboards ---------------------------------------------------
    def rebuild_leaderboard(self, board_key: str, column: str, period: str, start: datetime | None, end: datetime | None) -> int:
        """Materialize one board. `column` is whitelisted; never interpolate user input into SQL."""
        if column not in ("rank_score", "total_kills", "total_damage"):
            raise ValueError(f"unsupported leaderboard column {column}")
        where = f"{column} IS NOT NULL"
        params: dict = {"board": board_key, "period": period}
        if start is not None:
            # Sargable range on captured_at -> uses ix_snap_player_time / ix_snap_time
            where += " AND captured_at >= :start AND captured_at < :end"
            params.update(start=start, end=end)

        def rebuild() -> int:
            with self.engine.begin() as conn:
                conn.execute(text("DELETE FROM leaderboard_entries WHERE board_key = :board AND period = :period"), params)
                result = conn.execute(
                    text(
                        f"""INSERT INTO leaderboard_entries (board_key, period, player_id, position, value, delta_value, computed_at)
                            SELECT :board, :period, player_id,
                                   RANK() OVER (ORDER BY last_val DESC),
                                   last_val, last_val - first_val, UTC_TIMESTAMP(3)
                            FROM (
                              SELECT DISTINCT player_id,
                                     FIRST_VALUE(CAST({column} AS SIGNED)) OVER (PARTITION BY player_id ORDER BY captured_at ASC)  AS first_val,
                                     FIRST_VALUE(CAST({column} AS SIGNED)) OVER (PARTITION BY player_id ORDER BY captured_at DESC) AS last_val
                              FROM player_stat_snapshots
                              WHERE {where}
                            ) per_player
                            JOIN players p ON p.id = per_player.player_id AND p.is_active = TRUE"""
                    ),
                    params,
                )
                return result.rowcount

        return retry_on_deadlock(rebuild)

    def delete_old_snapshots(self, days: int) -> int:
        cutoff = utcnow() - timedelta(days=days)
        with self.engine.begin() as conn:
            # Small batches so we never hold long locks on a hot table
            result = conn.execute(text("DELETE FROM player_stat_snapshots WHERE captured_at < :cutoff LIMIT 5000"), {"cutoff": cutoff})
            return result.rowcount

    # ---- run bookkeeping -------------------------------------------------
    def start_run(self, job: str, version: str) -> int:
        with self.engine.begin() as conn:
            result = conn.execute(
                text("INSERT INTO ingest_runs (job_name, app_version, started_at, status) VALUES (:job, :v, UTC_TIMESTAMP(3), 'running')"),
                {"job": job, "v": version},
            )
            return result.lastrowid

    def finish_run(self, run_id: int, status: str, requests: int, throttled: int, parse_errors: int, rows: int, error: str | None) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """UPDATE ingest_runs SET finished_at = UTC_TIMESTAMP(3), status = :status, requests_made = :req,
                       http_429_count = :t, parse_errors = :pe, rows_written = :rows, error_message = :err WHERE id = :id"""
                ),
                {"id": run_id, "status": status, "req": requests, "t": throttled, "pe": parse_errors, "rows": rows, "err": error},
            )
