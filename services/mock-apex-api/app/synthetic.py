"""Deterministic fake Apex data, shaped like the Apex Legends Status API.

The same player name always produces the same base stats, and stats grow
slowly with wall-clock time, so the leaderboard actually moves between polls.
Pure functions: no FastAPI imports, easy to unit test.

IMPORTANT: the response shapes here are a best guess at the real API. Once you
have a real key, save real responses into fixtures/ (see SETUP.md, step 3) and
fix any field names that differ, both here and in apex-ingest's parser.
"""

from __future__ import annotations

import hashlib
import random
import time

LEGENDS = [
    "Wraith", "Bloodhound", "Pathfinder", "Octane", "Lifeline", "Bangalore", "Gibraltar",
    "Horizon", "Valkyrie", "Seer", "Ash", "Catalyst", "Conduit", "Alter", "Crypto", "Wattson",
]
RANK_TIERS = [  # (min RP, name) — approximate; real thresholds change by season
    (0, "Rookie"), (1000, "Bronze"), (3000, "Silver"), (5400, "Gold"),
    (8200, "Platinum"), (11400, "Diamond"), (15000, "Master"),
]
MAPS = ["World's Edge", "Storm Point", "Broken Moon", "Kings Canyon", "Olympus", "E-District"]
SERVER_SERVICES = ["Origin_login", "EA_novafusion", "EA_accounts", "ApexOauth_Crossplay"]
REGIONS = ["US-East", "US-Central", "US-West", "EU-West", "EU-East", "South America", "Asia"]
EPOCH = 1_767_225_600  # 2026-01-01T00:00:00Z: stats "grow" from here


def _rng(*parts: str) -> random.Random:
    seed = int(hashlib.sha256("|".join(parts).encode()).hexdigest()[:16], 16)
    return random.Random(seed)


def rank_for(rp: int) -> tuple[str, int]:
    name = "Rookie"
    lower = 0
    for threshold, tier in RANK_TIERS:
        if rp >= threshold:
            name, lower = tier, threshold
    if name == "Master":
        return name, 0
    upper = next((t for t, _ in RANK_TIERS if t > lower), lower + 4000)
    span = max(1, (upper - lower) // 4)
    division = 4 - min(3, (rp - lower) // span)
    return name, int(division)


def bridge_payload(player: str, platform: str, now: float | None = None) -> dict:
    now = now or time.time()
    rng = _rng(player.lower(), platform)
    hours = max(0.0, (now - EPOCH) / 3600)
    skill = rng.uniform(0.3, 1.0)                     # stronger players grow faster
    rp = int(rng.randint(2000, 14000) + hours * skill * 2.5) % 24000
    kills = int(rng.randint(500, 20000) + hours * skill * 1.2)
    damage = kills * rng.randint(180, 320)
    wins = int(kills / rng.uniform(8, 20))
    level = min(2000, int(rng.randint(50, 900) + hours * 0.02))
    selected = rng.choice(LEGENDS)
    rank_name, rank_div = rank_for(rp)
    uid = str(int(hashlib.sha256(f"{player.lower()}|{platform}".encode()).hexdigest()[:12], 16))

    all_legends = {}
    for legend in rng.sample(LEGENDS, 6):
        share = rng.uniform(0.05, 0.4)
        all_legends[legend] = {
            "data": [
                {"name": "BR Kills", "value": int(kills * share), "key": "kills"},
                {"name": "BR Damage", "value": int(damage * share), "key": "damage"},
            ]
        }
    if selected not in all_legends:
        all_legends[selected] = {"data": [{"name": "BR Kills", "value": int(kills * 0.1), "key": "kills"}]}

    return {
        "global": {
            "name": player,
            "uid": uid,
            "platform": platform,
            "level": level,
            "toNextLevelPercent": rng.randint(0, 99),
            "rank": {
                "rankScore": rp,
                "rankName": rank_name,
                "rankDiv": rank_div,
                "rankedSeason": "synthetic_season",
            },
        },
        "realtime": {
            "lobbyState": "open",
            "isOnline": int(rng.random() > 0.5),
            "isInGame": 0,
            "canJoin": 1,
            "selectedLegend": selected,
            "currentState": "inLobby",
        },
        "legends": {"selected": {"LegendName": selected, **all_legends[selected]}, "all": all_legends},
        "total": {
            "kills": {"name": "BR Kills", "value": kills},
            "damage": {"name": "BR Damage", "value": damage},
            "wins": {"name": "BR Wins", "value": wins},
        },
    }


def predator_payload(now: float | None = None) -> dict:
    now = now or time.time()
    days = max(0.0, (now - EPOCH) / 86400)
    out: dict = {"RP": {}}
    for i, platform in enumerate(["PC", "PS4", "X1", "SWITCH"]):
        base = [16500, 15800, 15200, 14100][i]
        out["RP"][platform] = {
            "foundRank": 750,
            "val": int(base + (days % 45) * 120),     # rises over a ~45-day split, then resets
            "uid": "0",
            "updateTimestamp": int(now),
            "totalMastersAndPreds": int(3000 + (days % 45) * 60 + i * 400),
        }
    return out


def maprotation_payload(now: float | None = None) -> dict:
    now = int(now or time.time())

    def block(mode: str, minutes: int) -> dict:
        period = minutes * 60
        slot = now // period
        offset = {"battle_royale": 0, "ranked": 2, "ltm": 4}[mode]
        current_map = MAPS[(slot + offset) % len(MAPS)]
        next_map = MAPS[(slot + offset + 1) % len(MAPS)]
        start, end = slot * period, (slot + 1) * period
        return {
            "current": {"start": start, "end": end, "map": current_map, "remainingSecs": end - now},
            "next": {"start": end, "end": end + period, "map": next_map},
        }

    return {"battle_royale": block("battle_royale", 90), "ranked": block("ranked", 1440), "ltm": block("ltm", 30)}


def servers_payload(now: float | None = None) -> dict:
    now = int(now or time.time())
    rng = _rng(str(now // 300))   # changes every 5 minutes
    out: dict = {}
    for service in SERVER_SERVICES:
        out[service] = {}
        for region in REGIONS:
            roll = rng.random()
            status = "UP" if roll > 0.06 else ("SLOW" if roll > 0.015 else "DOWN")
            out[service][region] = {
                "Status": status,
                "HTTPCode": 200 if status != "DOWN" else 503,
                "ResponseTime": rng.randint(20, 120) if status == "UP" else rng.randint(400, 2500),
                "QueryTimestamp": now,
            }
    return out
