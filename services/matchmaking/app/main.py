"""matchmaking: queue players into lobbies by RP using their real ranked points."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from patchday_common.app_factory import create_app
from patchday_common.db import make_engine, ping
from patchday_common.settings import CommonSettings

from .worker import RESOLVED, Matcher


class Settings(CommonSettings):
    service_name: str = "matchmaking"
    ticket_timeout_s: int = 120
    run_matcher: bool = True


settings = Settings()
engine = make_engine(settings, pool_size=8)
matcher = Matcher(engine, settings.app_version, settings.bad_release, settings.ticket_timeout_s)


@asynccontextmanager
async def lifespan(_app):
    if settings.run_matcher:
        matcher.start()
    yield
    matcher.stop()


app = create_app(settings, "PatchDay matchmaking", readiness_check=lambda: ping(engine), lifespan=lifespan)


class QueueRequest(BaseModel):
    player_id: int
    region: str = Field(default="US-East", max_length=16)
    game_mode: str = Field(default="ranked", max_length=32)


@app.post("/queue", status_code=202)
def enqueue(body: QueueRequest):
    with engine.begin() as conn:
        rp = conn.execute(
            text(
                """SELECT rank_score FROM player_stat_snapshots
                   WHERE player_id = :pid AND rank_score IS NOT NULL
                   ORDER BY captured_at DESC LIMIT 1"""
            ),
            {"pid": body.player_id},
        ).scalar()
        if rp is None:
            exists = conn.execute(text("SELECT 1 FROM players WHERE id = :pid AND is_active"), {"pid": body.player_id}).scalar()
            if not exists:
                raise HTTPException(404, "unknown player")
            rp = 0  # tracked but not polled yet
        already = conn.execute(
            text("SELECT id FROM queue_tickets WHERE player_id = :pid AND status = 'waiting' LIMIT 1"), {"pid": body.player_id}
        ).scalar()
        if already:
            return {"ticket_id": already, "status": "waiting", "note": "already queued"}
        ticket_id = conn.execute(
            text(
                """INSERT INTO queue_tickets (player_id, region, game_mode, rp_at_enqueue, handled_by_version)
                   VALUES (:pid, :region, :mode, :rp, :v)"""
            ),
            {"pid": body.player_id, "region": body.region, "mode": body.game_mode, "rp": rp, "v": settings.app_version},
        ).lastrowid
    return {"ticket_id": ticket_id, "status": "waiting", "rp": rp}


@app.get("/queue/{ticket_id}")
def ticket(ticket_id: int):
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """SELECT t.id, t.player_id, t.status, t.region, t.game_mode, t.rp_at_enqueue, t.enqueued_at,
                          t.resolved_at, t.lobby_id, l.avg_rp AS lobby_avg_rp, l.rp_spread AS lobby_rp_spread
                   FROM queue_tickets t LEFT JOIN lobbies l ON l.id = t.lobby_id WHERE t.id = :id"""
            ),
            {"id": ticket_id},
        ).first()
    if row is None:
        raise HTTPException(404, "ticket not found")
    return dict(row._mapping)


@app.delete("/queue/{ticket_id}", status_code=204)
def cancel(ticket_id: int):
    with engine.begin() as conn:
        result = conn.execute(
            text("UPDATE queue_tickets SET status='cancelled', resolved_at=UTC_TIMESTAMP(3) WHERE id=:id AND status='waiting'"),
            {"id": ticket_id},
        )
    if result.rowcount:
        RESOLVED.labels("cancelled", settings.app_version).inc()


@app.get("/lobbies/{lobby_id}")
def lobby(lobby_id: int):
    with engine.connect() as conn:
        info = conn.execute(text("SELECT * FROM lobbies WHERE id = :id"), {"id": lobby_id}).first()
        if info is None:
            raise HTTPException(404, "lobby not found")
        players = conn.execute(
            text(
                """SELECT p.id, p.player_name, p.platform, t.rp_at_enqueue AS rp
                   FROM queue_tickets t JOIN players p ON p.id = t.player_id
                   WHERE t.lobby_id = :id ORDER BY t.rp_at_enqueue DESC"""
            ),
            {"id": lobby_id},
        )
        return {"lobby": dict(info._mapping), "players": [dict(r._mapping) for r in players]}
