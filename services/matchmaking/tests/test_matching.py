import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.matching import BAD, GOOD, MatchConfig, Ticket, allowed_spread, form_lobbies  # noqa: E402


def tickets(rps, waited=0.0):
    return [Ticket(i, i, rp, waited) for i, rp in enumerate(rps)]


def test_forms_lobby_when_close_in_rp():
    lobbies = form_lobbies(tickets([5000, 5100, 5200, 5300, 5400, 5500]), GOOD)
    assert len(lobbies) == 1 and len(lobbies[0]) == 6


def test_no_lobby_when_spread_too_wide_and_fresh():
    assert form_lobbies(tickets([1000, 3000, 5000, 7000, 9000, 11000]), GOOD) == []


def test_spread_widens_with_wait():
    cfg = MatchConfig(base_spread=1000, widen_per_s=100, max_spread=5000)
    assert allowed_spread(cfg, 0) == 1000
    assert allowed_spread(cfg, 20) == 3000
    assert allowed_spread(cfg, 999) == 5000
    lobbies = form_lobbies(tickets([1000, 1500, 2000, 2500, 3000, 4500], waited=40), cfg)
    assert len(lobbies) == 1


def test_bad_release_starves_queue():
    # Realistic spread of RP: GOOD matches eventually, BAD never does
    rps = [4000 + i * 150 for i in range(30)]
    assert len(form_lobbies(tickets(rps, waited=60), GOOD)) == 5
    assert form_lobbies(tickets(rps, waited=60), BAD) == []


def test_each_ticket_used_once():
    lobbies = form_lobbies(tickets([5000 + i * 10 for i in range(13)]), GOOD)
    ids = [t.id for lobby in lobbies for t in lobby]
    assert len(ids) == len(set(ids)) == 12
