"""Lobby formation by RP band. Pure function: give it tickets, get lobbies back.

Rule: sort waiting players by RP; slide a window of `lobby_size` players; a
window is a valid lobby if max RP - min RP <= allowed spread. The allowed
spread WIDENS the longer the oldest player in the window has waited, which is
how real matchmakers trade match quality for queue time.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Ticket:
    id: int
    player_id: int
    rp: int
    waited_s: float


@dataclass(frozen=True)
class MatchConfig:
    lobby_size: int = 6
    base_spread: int = 1500
    widen_per_s: float = 40.0
    max_spread: int = 8000


GOOD = MatchConfig()
# BAD RELEASE `matchmaking-timeout`: someone tightened matching "for fairness"
# and forgot the widening. Almost nobody is ever within 50 RP of 5 others.
BAD = MatchConfig(base_spread=50, widen_per_s=0.0, max_spread=50)


def allowed_spread(cfg: MatchConfig, waited_s: float) -> int:
    return int(min(cfg.max_spread, cfg.base_spread + cfg.widen_per_s * waited_s))


def form_lobbies(tickets: list[Ticket], cfg: MatchConfig) -> list[list[Ticket]]:
    pool = sorted(tickets, key=lambda t: t.rp)
    lobbies: list[list[Ticket]] = []
    i = 0
    while i + cfg.lobby_size <= len(pool):
        window = pool[i : i + cfg.lobby_size]
        spread = window[-1].rp - window[0].rp
        oldest_wait = max(t.waited_s for t in window)
        if spread <= allowed_spread(cfg, oldest_wait):
            lobbies.append(window)
            i += cfg.lobby_size
        else:
            i += 1
    return lobbies
