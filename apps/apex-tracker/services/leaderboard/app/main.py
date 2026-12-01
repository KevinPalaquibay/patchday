"""leaderboard: your own leaderboards, Predator RP watch, map rotation, server status."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException, Query
from sqlalchemy import text

from patchday_common.app_factory import create_app
from patchday_common.db import make_engine, ping
from patchday_common.settings import CommonSettings


class Settings(CommonSettings):
    service_name: str = "leaderboard"
    mysql_database: str = "apex_tracker_dev"


settings = Settings()
engine = make_engine(settings)
app = create_app(settings, "PatchDay leaderboard", readiness_check=lambda: ping(engine))

ATTRIBUTION = "Data provided by Apex Legends Status (https://apexlegendsstatus.com)"
BOARDS = {"rp": "rank_score", "kills": "total_kills", "damage": "total_damage"}


def current_week_label(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


@app.get("/leaderboards/{board_key}")
def leaderboard(
    board_key: Literal["rp", "kills", "damage"],
    period: str = Query("week", description="'week', 'all_time', or a label like 2026-W48"),
    limit: int = Query(50, ge=1, le=500),
):
    label = current_week_label() if period == "week" else period

    if settings.is_bad("slow-leaderboard") and board_key == "rp":
        return _live_leaderboard_bad(limit)

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """SELECT e.position, p.id AS player_id, p.player_name, p.platform, p.is_pro,
                          e.value, e.delta_value, e.computed_at
                   FROM leaderboard_entries e
                   JOIN players p ON p.id = e.player_id
                   WHERE e.board_key = :board AND e.period = :period
                   ORDER BY e.position
                   LIMIT :limit"""
            ),
            {"board": board_key, "period": label, "limit": limit},
        )
        entries = [dict(r._mapping) for r in rows]
    return {"board": board_key, "period": label, "entries": entries, "attribution": ATTRIBUTION}


def _live_leaderboard_bad(limit: int) -> dict:
    """BAD RELEASE `slow-leaderboard`.

    Someone wanted 'real-time' standings, so this skips the materialized table
    and ranks straight from raw snapshots. Two mistakes:
      1. YEARWEEK(captured_at) wraps the column in a function -> no index use,
         full scan of player_stat_snapshots on every request.
      2. It runs on the hot read path instead of in the ingest job.
    Fine with 100 rows in dev; p99 explodes once the table has real history.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """SELECT p.id AS player_id, p.player_name, p.platform, p.is_pro,
                          MAX(s.rank_score) AS value
                   FROM player_stat_snapshots s
                   JOIN players p ON p.id = s.player_id
                   WHERE YEARWEEK(s.captured_at, 3) = YEARWEEK(UTC_TIMESTAMP(), 3)
                   GROUP BY p.id, p.player_name, p.platform, p.is_pro
                   ORDER BY value DESC
                   LIMIT :limit"""
            ),
            {"limit": limit},
        )
        entries = [{"position": i + 1, **dict(r._mapping)} for i, r in enumerate(rows)]
    return {"board": "rp", "period": current_week_label(), "entries": entries, "attribution": ATTRIBUTION}


@app.get("/predator")
def predator(platform: Literal["PC", "PS4", "X1", "SWITCH"] = "PC", days: int = Query(14, ge=1, le=120)):
    since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)
    with engine.connect() as conn:
        rows = [
            dict(r._mapping)
            for r in conn.execute(
                text(
                    """SELECT captured_at, points_needed, masters_count
                       FROM predator_thresholds
                       WHERE platform = :platform AND ranked_mode = 'RP' AND captured_at >= :since
                       ORDER BY captured_at"""
                ),
                {"platform": platform, "since": since},
            )
        ]
    if not rows:
        raise HTTPException(404, "no predator data yet; is apex-ingest running?")
    return {
        "platform": platform,
        "current": rows[-1],
        "change": rows[-1]["points_needed"] - rows[0]["points_needed"],
        "history": rows,
        "attribution": ATTRIBUTION,
    }


@app.get("/maps")
def maps():
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """SELECT m.game_mode, m.current_map, m.current_ends_at, m.next_map, m.next_starts_at, m.captured_at
                   FROM map_rotations m
                   JOIN (SELECT game_mode, MAX(captured_at) AS latest FROM map_rotations GROUP BY game_mode) last
                     ON last.game_mode = m.game_mode AND last.latest = m.captured_at"""
            )
        )
        return {"modes": [dict(r._mapping) for r in rows], "attribution": ATTRIBUTION}


@app.get("/status")
def server_status():
    with engine.connect() as conn:
        latest = conn.execute(text("SELECT MAX(captured_at) FROM server_status_checks")).scalar()
        if latest is None:
            raise HTTPException(404, "no server status yet")
        rows = conn.execute(
            text(
                """SELECT service_name, region, status, response_ms FROM server_status_checks
                   WHERE captured_at = :latest ORDER BY service_name, region"""
            ),
            {"latest": latest},
        )
        checks = [dict(r._mapping) for r in rows]
    return {
        "captured_at": latest,
        "summary": {s: sum(1 for c in checks if c["status"] == s) for s in ("UP", "SLOW", "DOWN", "UNKNOWN")},
        "checks": checks,
        "attribution": "Data from apexlegendsstatus.com",
    }
