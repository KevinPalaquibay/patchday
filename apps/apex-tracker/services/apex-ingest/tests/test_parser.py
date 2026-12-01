import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.parser import ParseError, parse_bridge, parse_maprotation, parse_predator, parse_servers  # noqa: E402

FIXTURES = ROOT.parent / "mock-apex-api" / "fixtures"


def synthetic_bridge():
    # Load the mock's generator by path so both services' `app` packages don't collide
    import importlib.util

    spec = importlib.util.spec_from_file_location("mock_synthetic", ROOT.parent / "mock-apex-api" / "app" / "synthetic.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parse_synthetic_bridge():
    payload = synthetic_bridge().bridge_payload("Kevin", "PC")
    snap = parse_bridge(payload)
    assert snap.player_name == "Kevin"
    assert snap.uid
    assert snap.rank_score is not None and snap.total_kills is not None
    assert snap.legends, "expected per-legend stats"


def test_error_payload_raises():
    with pytest.raises(ParseError):
        parse_bridge({"Error": "Player not found"})


def test_missing_optional_fields_are_none():
    snap = parse_bridge({"global": {"uid": "1", "name": "x"}})
    assert snap.rank_score is None and snap.total_kills is None and snap.legends == []


def test_bad_release_upstream_schema_breaks_parsing():
    payload = synthetic_bridge().bridge_payload("Kevin", "PC")
    with pytest.raises(KeyError):
        parse_bridge(payload, bad_release="upstream-schema")


def test_world_payloads():
    mod = synthetic_bridge()
    assert parse_predator(mod.predator_payload())
    assert {r.game_mode for r in parse_maprotation(mod.maprotation_payload())} == {"battle_royale", "ranked", "ltm"}
    assert parse_servers(mod.servers_payload())


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("bridge_*.json")), ids=lambda p: p.name)
def test_real_bridge_fixtures_parse(path):
    """Runs against every REAL response you saved (SETUP.md step 3)."""
    snap = parse_bridge(json.loads(path.read_text()))
    assert snap.uid and snap.player_name
    assert snap.rank_score is not None, "rank_score missing: check global.rank.rankScore in the real JSON"
