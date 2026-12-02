"""profiles: tracked players, their latest stats, history and per-legend breakdown."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from patchday_common.app_factory import create_app
from patchday_common.db import make_engine, ping
from patchday_common.settings import CommonSettings

from .cache import Cache
from .legends import legend_class


class Settings(CommonSettings):
    service_name: str = "profiles"
    mysql_database: str = "apex_tracker_dev"
    cache_ttl_s: int = 30


settings = Settings()
engine = make_engine(settings)
cache = Cache(settings.redis_url, settings.app_version, settings.cache_ttl_s)
app = create_app(settings, "PatchDay profiles", readiness_check=lambda: ping(engine))

ATTRIBUTION = "Data provided by Apex Legends Status (https://apexlegendsstatus.com)"

# BAD RELEASE `memory-leak`: an "optimization" that memoizes every response
# forever in a module-level list. Memory grows until the pod is OOMKilled.
_leaky_cache: list = []


class NewPlayer(BaseModel):
    player_name: str = Field(min_length=1, max_length=64)
    platform: Literal["PC", "PS4", "X1", "SWITCH"]
    is_pro: bool = False
    poll_interval_s: int = Field(default=600, ge=60, le=86400)


LATEST_SQL = """
SELECT p.id, p.player_name, p.platform, p.uid, p.is_pro, p.last_polled_at,
       s.id AS snapshot_id, s.captured_at, s.account_level, s.rank_name, s.rank_division, s.rank_score,
       s.total_kills, s.total_damage, s.total_wins, s.selected_legend, s.is_online
FROM players p
LEFT JOIN player_stat_snapshots s ON s.id = (
    SELECT s2.id FROM player_stat_snapshots s2
    WHERE s2.player_id = p.id
    ORDER BY s2.captured_at DESC LIMIT 1        -- uses ix_snap_player_time
)
WHERE p.is_active = TRUE {extra}
"""


@app.get("/players")
def list_players(limit: int = Query(100, le=500)):
    with engine.connect() as conn:
        rows = conn.execute(text(LATEST_SQL.format(extra="") + " ORDER BY p.player_name LIMIT :limit"), {"limit": limit})
        return {"players": [dict(r._mapping) for r in rows], "attribution": ATTRIBUTION}


@app.post("/players", status_code=201)
def add_player(body: NewPlayer):
    try:
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    """INSERT INTO players (platform, player_name, is_pro, poll_interval_s)
                       VALUES (:platform, :name, :pro, :interval)"""
                ),
                {"platform": body.platform, "name": body.player_name, "pro": body.is_pro, "interval": body.poll_interval_s},
            )
            return {"id": result.lastrowid, "status": "tracking; stats appear after the next ingest cycle"}
    except IntegrityError:
        raise HTTPException(409, "player already tracked") from None


@app.get("/players/{player_id}")
def get_player(player_id: int):
    if settings.is_bad("memory-leak"):
        _leaky_cache.append(bytearray(256 * 1024))   # ~256 KB per request, never freed
    # Versioned key: stable and canary must NOT share cached responses, or the
    # canary serves stable's output and its bugs never show up in its metrics.
    key = f"profile:{settings.app_version}:{player_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    with engine.connect() as conn:
        row = conn.execute(text(LATEST_SQL.format(extra="AND p.id = :id")), {"id": player_id}).first()
        if row is None:
            raise HTTPException(404, "player not found")
        profile = dict(row._mapping)
        legends = []
        if profile["snapshot_id"]:
            legends = [
                dict(r._mapping)
                for r in conn.execute(
                    text(
                        """SELECT legend_name, stat_key, stat_value FROM legend_stat_snapshots
                           WHERE snapshot_id = :sid ORDER BY stat_key, stat_value DESC"""
                    ),
                    {"sid": profile["snapshot_id"]},
                )
            ]

    profile["selected_legend_class"] = legend_class(profile["selected_legend"], settings.bad_release)
    for item in legends:
        item["legend_class"] = legend_class(item["legend_name"], settings.bad_release)
    response = {"player": profile, "legends": legends, "attribution": ATTRIBUTION}

    cache.set(key, response)
    return response


@app.get("/players/{player_id}/history")
def history(player_id: int, days: int = Query(7, ge=1, le=90)):
    since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """SELECT captured_at, rank_score, rank_name, total_kills, total_damage, total_wins
                   FROM player_stat_snapshots
                   WHERE player_id = :id AND captured_at >= :since
                   ORDER BY captured_at"""
            ),
            {"id": player_id, "since": since},
        )
        points = [dict(r._mapping) for r in rows]
    if not points:
        return {"player_id": player_id, "points": [], "rp_gain": None}
    first, last = points[0]["rank_score"], points[-1]["rank_score"]
    gain = (last - first) if first is not None and last is not None else None
    return {"player_id": player_id, "points": points, "rp_gain": gain}


@app.delete("/players/{player_id}", status_code=204)
def stop_tracking(player_id: int):
    with engine.begin() as conn:
        conn.execute(text("UPDATE players SET is_active = FALSE WHERE id = :id"), {"id": player_id})
    cache.delete(f"profile:{settings.app_version}:{player_id}")
# demo: PR comment test
