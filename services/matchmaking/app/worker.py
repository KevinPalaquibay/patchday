"""Background matcher: claims waiting tickets with SELECT ... FOR UPDATE SKIP LOCKED.

Every pod runs one matcher thread. SKIP LOCKED means N pods can pull from the
same queue at once without two pods matching the same player, and without
blocking each other.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy import Engine, text

from .matching import BAD, GOOD, Ticket, form_lobbies

log = logging.getLogger("matchmaking.worker")

RESOLVED = Counter("matchmaking_tickets_resolved_total", "Tickets resolved", ["outcome", "version"])
LOBBIES = Counter("matchmaking_lobbies_formed_total", "Lobbies formed", ["version"])
WAIT = Histogram("matchmaking_wait_seconds", "Queue wait until matched", ["version"], buckets=(1, 2, 5, 10, 20, 30, 60, 120))
DEPTH = Gauge("matchmaking_queue_depth", "Waiting tickets for this version", ["version"])


class Matcher(threading.Thread):
    def __init__(self, engine: Engine, version: str, bad_release: str, timeout_s: int = 120, interval_s: float = 1.0) -> None:
        super().__init__(daemon=True, name="matcher")
        self.engine = engine
        self.version = version
        self.cfg = BAD if bad_release == "matchmaking-timeout" else GOOD
        self.timeout_s = timeout_s
        self.interval_s = interval_s
        self.stop_event = threading.Event()

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.match_once()
                self.sweep_timeouts()
            except Exception:  # noqa: BLE001
                log.exception("matcher iteration failed")
            self.stop_event.wait(self.interval_s)

    def match_once(self) -> None:
        with self.engine.connect() as conn:
            queues = conn.execute(
                text(
                    """SELECT DISTINCT region, game_mode FROM queue_tickets
                       WHERE status = 'waiting' AND handled_by_version = :v"""
                ),
                {"v": self.version},
            ).all()
            depth = conn.execute(
                text("SELECT COUNT(*) FROM queue_tickets WHERE status='waiting' AND handled_by_version=:v"), {"v": self.version}
            ).scalar()
            DEPTH.labels(self.version).set(depth or 0)

        for region, mode in queues:
            with self.engine.begin() as conn:   # one transaction holds the row locks
                rows = conn.execute(
                    text(
                        """SELECT id, player_id, rp_at_enqueue, enqueued_at FROM queue_tickets
                           WHERE status = 'waiting' AND handled_by_version = :v
                             AND region = :region AND game_mode = :mode
                           ORDER BY enqueued_at
                           LIMIT 300
                           FOR UPDATE SKIP LOCKED"""
                    ),
                    {"v": self.version, "region": region, "mode": mode},
                ).all()
                now = datetime.now(UTC).replace(tzinfo=None)
                tickets = [Ticket(r.id, r.player_id, r.rp_at_enqueue, (now - r.enqueued_at).total_seconds()) for r in rows]
                for lobby in form_lobbies(tickets, self.cfg):
                    rps = [t.rp for t in lobby]
                    lobby_id = conn.execute(
                        text("INSERT INTO lobbies (region, game_mode, avg_rp, rp_spread) VALUES (:r, :m, :avg, :spread)"),
                        {"r": region, "m": mode, "avg": sum(rps) // len(rps), "spread": max(rps) - min(rps)},
                    ).lastrowid
                    ids = [t.id for t in lobby]
                    conn.execute(
                        text(
                            "UPDATE queue_tickets SET status='matched', lobby_id=:lobby, resolved_at=UTC_TIMESTAMP(3) "
                            "WHERE id IN :ids"
                        ).bindparams(_expanding("ids")),
                        {"lobby": lobby_id, "ids": ids},
                    )
                    LOBBIES.labels(self.version).inc()
                    RESOLVED.labels("matched", self.version).inc(len(lobby))
                    for t in lobby:
                        WAIT.labels(self.version).observe(t.waited_s)

    def sweep_timeouts(self) -> None:
        """Time out stale tickets of ANY version (a rolled-back canary leaves orphans).

        The metric is labelled with the ticket's version, not ours, so timeouts
        are blamed on the release that accepted the ticket.
        """
        with self.engine.begin() as conn:
            rows = conn.execute(
                text(
                    """SELECT id, handled_by_version FROM queue_tickets
                       WHERE status = 'waiting' AND enqueued_at < UTC_TIMESTAMP(3) - INTERVAL :t SECOND
                       LIMIT 500 FOR UPDATE SKIP LOCKED"""
                ),
                {"t": self.timeout_s},
            ).all()
            if not rows:
                return
            conn.execute(
                text("UPDATE queue_tickets SET status='timed_out', resolved_at=UTC_TIMESTAMP(3) WHERE id IN :ids").bindparams(
                    _expanding("ids")
                ),
                {"ids": [r.id for r in rows]},
            )
        for r in rows:
            RESOLVED.labels("timed_out", r.handled_by_version).inc()

    def stop(self) -> None:
        self.stop_event.set()


def _expanding(name: str):
    from sqlalchemy import bindparam

    return bindparam(name, expanding=True)

