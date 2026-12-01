"""Ingest SQL against real MySQL (CI). Uses the patchday_app_dev database."""

import importlib.util
import os
import sys
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("PATCHDAY_IT_MYSQL"), reason="set PATCHDAY_IT_MYSQL=1 to run against MySQL")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def synthetic():
    spec = importlib.util.spec_from_file_location("mock_synthetic", ROOT.parent / "mock-apex-api" / "app" / "synthetic.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def repo():
    from sqlalchemy import create_engine

    from app.repository import IngestRepository

    url = (
        f"mysql+pymysql://root:{os.environ.get('MYSQL_ROOT_PASSWORD', 'devpass')}"
        f"@{os.environ.get('MYSQL_HOST', '127.0.0.1')}:{os.environ.get('MYSQL_PORT', '3306')}/patchday_app_dev"
    )
    return IngestRepository(create_engine(url, future=True))


def test_snapshot_leaderboard_roundtrip(repo):
    from datetime import UTC, datetime

    from sqlalchemy import text

    from app.jobs import iso_week_bounds
    from app.parser import parse_bridge

    mod = synthetic()
    names = [f"it_{uuid.uuid4().hex[:8]}" for _ in range(3)]
    with repo.engine.begin() as conn:
        ids = [conn.execute(text("INSERT INTO players (platform, player_name) VALUES ('PC', :n)"), {"n": n}).lastrowid for n in names]

    due = {p["id"] for p in repo.players_due(500)}
    assert set(ids) <= due

    for pid, name in zip(ids, names, strict=True):
        payload = mod.bridge_payload(name, "PC")
        assert repo.save_snapshot(pid, parse_bridge(payload), "mock", payload) >= 1

    period, start, end = iso_week_bounds(datetime.now(UTC).replace(tzinfo=None))
    assert repo.rebuild_leaderboard("rp", "rank_score", period, start, end) >= 3
    assert repo.rebuild_leaderboard("kills", "total_kills", "all_time", None, None) >= 3

    with repo.engine.connect() as conn:
        positions = conn.execute(
            text("SELECT position FROM leaderboard_entries WHERE board_key='rp' AND period=:p ORDER BY position"), {"p": period}
        ).scalars().all()
    assert positions[0] == 1

    preds = mod.predator_payload()
    from app.parser import parse_maprotation, parse_predator, parse_servers

    assert repo.save_predator(parse_predator(preds)) == 4
    assert repo.save_maps(parse_maprotation(mod.maprotation_payload())) == 3
    assert repo.save_servers(parse_servers(mod.servers_payload())) > 0
    run = repo.start_run("it", "test")
    repo.finish_run(run, "succeeded", 1, 0, 0, 1, None)
