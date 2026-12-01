"""Matcher SQL (SKIP LOCKED, expanding IN) against real MySQL (CI)."""

import os
import sys
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("PATCHDAY_IT_MYSQL"), reason="set PATCHDAY_IT_MYSQL=1 to run against MySQL")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_matcher_forms_lobby_and_times_out(monkeypatch):
    from sqlalchemy import create_engine, text

    from app.worker import Matcher

    url = (
        f"mysql+pymysql://root:{os.environ.get('MYSQL_ROOT_PASSWORD', 'devpass')}"
        f"@{os.environ.get('MYSQL_HOST', '127.0.0.1')}:{os.environ.get('MYSQL_PORT', '3306')}/patchday_app_dev"
    )
    engine = create_engine(url, future=True)
    version = f"it-{uuid.uuid4().hex[:6]}"
    with engine.begin() as conn:
        pids = [
            conn.execute(text("INSERT INTO players (platform, player_name) VALUES ('PC', :n)"), {"n": f"mm_{uuid.uuid4().hex[:8]}"}).lastrowid
            for _ in range(7)
        ]
        for i, pid in enumerate(pids):
            conn.execute(
                text("""INSERT INTO queue_tickets (player_id, region, game_mode, rp_at_enqueue, handled_by_version)
                        VALUES (:p, 'US-East', 'ranked', :rp, :v)"""),
                {"p": pid, "rp": 5000 + i * 10, "v": version},
            )

    m = Matcher(engine, version, bad_release="", timeout_s=0)
    m.match_once()
    with engine.connect() as conn:
        statuses = conn.execute(
            text("SELECT status FROM queue_tickets WHERE handled_by_version=:v"), {"v": version}
        ).scalars().all()
    assert statuses.count("matched") == 6 and statuses.count("waiting") == 1

    m.sweep_timeouts()
    with engine.connect() as conn:
        left = conn.execute(text("SELECT status FROM queue_tickets WHERE handled_by_version=:v AND status='waiting'"), {"v": version}).all()
    assert left == []
