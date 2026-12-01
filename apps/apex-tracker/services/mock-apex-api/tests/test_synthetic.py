import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import synthetic  # noqa: E402


def test_same_player_same_base_stats():
    a = synthetic.bridge_payload("Kevin", "PC", now=synthetic.EPOCH)
    b = synthetic.bridge_payload("Kevin", "PC", now=synthetic.EPOCH)
    assert a == b


def test_stats_grow_over_time():
    early = synthetic.bridge_payload("Kevin", "PC", now=synthetic.EPOCH)
    later = synthetic.bridge_payload("Kevin", "PC", now=synthetic.EPOCH + 86400 * 3)
    assert later["total"]["kills"]["value"] > early["total"]["kills"]["value"]


def test_rank_for_boundaries():
    assert synthetic.rank_for(0)[0] == "Rookie"
    assert synthetic.rank_for(11400)[0] == "Diamond"
    assert synthetic.rank_for(16000) == ("Master", 0)
    assert synthetic.rank_for(5400)[1] == 4  # bottom of Gold is Gold IV


def test_maprotation_has_all_modes():
    data = synthetic.maprotation_payload(now=synthetic.EPOCH)
    assert set(data) == {"battle_royale", "ranked", "ltm"}
    assert data["battle_royale"]["current"]["map"] in synthetic.MAPS
