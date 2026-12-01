"""Turn Apex API JSON into rows. Pure functions, no I/O.

Defensive on purpose: this is a third-party API we don't control. Missing
optional fields become None; missing REQUIRED fields raise ParseError, which
is counted in apex_ingest_parse_errors_total (a rollout health check).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


class ParseError(ValueError):
    pass


@dataclass
class LegendStat:
    legend_name: str
    stat_key: str
    stat_value: int


@dataclass
class PlayerSnapshot:
    uid: str
    player_name: str
    platform: str | None
    account_level: int | None
    rank_name: str | None
    rank_division: int | None
    rank_score: int | None
    total_kills: int | None
    total_damage: int | None
    total_wins: int | None
    selected_legend: str | None
    is_online: bool | None
    legends: list[LegendStat] = field(default_factory=list)


def _int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _total(totals: dict, *keys: str) -> int | None:
    """Totals look like {"kills": {"name": "BR Kills", "value": 123}}; key names vary."""
    for key in keys:
        entry = totals.get(key)
        if isinstance(entry, dict) and "value" in entry:
            return _int(entry["value"])
        if entry is not None and not isinstance(entry, dict):
            return _int(entry)
    # Fall back to fuzzy match on keys like "wins_season_27"
    for key, entry in totals.items():
        if any(key.startswith(k) for k in keys) and isinstance(entry, dict):
            return _int(entry.get("value"))
    return None


def parse_bridge(payload: Any, bad_release: str = "") -> PlayerSnapshot:
    if not isinstance(payload, dict):
        raise ParseError("bridge payload is not an object")
    if "Error" in payload:
        raise ParseError(f"API error: {payload['Error']}")
    glob = payload.get("global")
    if not isinstance(glob, dict):
        raise ParseError("missing 'global'")
    uid = glob.get("uid")
    name = glob.get("name")
    if uid in (None, "") or not name:
        raise ParseError("missing global.uid or global.name")

    rank = glob.get("rank") or {}
    if bad_release == "upstream-schema":
        # BAD RELEASE: someone "updated" the parser for a field rename that
        # never happened. Every player now fails to parse.
        rank_score = _int(rank["rankPoints"])
    else:
        rank_score = _int(rank.get("rankScore"))

    realtime = payload.get("realtime") or {}
    totals = payload.get("total") or {}

    legends: list[LegendStat] = []
    for legend_name, legend in ((payload.get("legends") or {}).get("all") or {}).items():
        for item in (legend or {}).get("data") or []:
            key, value = item.get("key"), _int(item.get("value"))
            if key and value is not None:
                legends.append(LegendStat(legend_name, str(key)[:64], value))

    online = realtime.get("isOnline")
    return PlayerSnapshot(
        uid=str(uid),
        player_name=str(name),
        platform=glob.get("platform"),
        account_level=_int(glob.get("level")),
        rank_name=rank.get("rankName"),
        rank_division=_int(rank.get("rankDiv")),
        rank_score=rank_score,
        total_kills=_total(totals, "kills", "specialEvent_kills"),
        total_damage=_total(totals, "damage", "specialEvent_damage"),
        total_wins=_total(totals, "wins", "specialEvent_wins"),
        selected_legend=realtime.get("selectedLegend") or (payload.get("legends") or {}).get("selected", {}).get("LegendName"),
        is_online=None if online is None else bool(_int(online)),
        legends=legends,
    )


@dataclass
class PredatorRow:
    platform: str
    ranked_mode: str
    points_needed: int
    masters_count: int | None


def parse_predator(payload: Any) -> list[PredatorRow]:
    if not isinstance(payload, dict) or "Error" in payload:
        raise ParseError("bad predator payload")
    rows = []
    for mode in ("RP", "AP"):
        for platform, entry in (payload.get(mode) or {}).items():
            if platform not in ("PC", "PS4", "X1", "SWITCH") or not isinstance(entry, dict):
                continue
            points = _int(entry.get("val"))
            if points is None:
                continue
            rows.append(PredatorRow(platform, mode, points, _int(entry.get("totalMastersAndPreds"))))
    if not rows:
        raise ParseError("predator payload had no usable rows")
    return rows


@dataclass
class MapRow:
    game_mode: str
    current_map: str
    current_ends_at: datetime | None
    next_map: str | None
    next_starts_at: datetime | None


def _ts(value: Any) -> datetime | None:
    seconds = _int(value)
    return datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None) if seconds else None


def parse_maprotation(payload: Any) -> list[MapRow]:
    if not isinstance(payload, dict) or "Error" in payload:
        raise ParseError("bad maprotation payload")
    rows = []
    for mode, block in payload.items():
        if not isinstance(block, dict) or "current" not in block:
            continue
        current, nxt = block.get("current") or {}, block.get("next") or {}
        if not current.get("map"):
            continue
        rows.append(MapRow(mode[:32], current["map"], _ts(current.get("end")), nxt.get("map"), _ts(nxt.get("start"))))
    if not rows:
        raise ParseError("maprotation payload had no modes")
    return rows


@dataclass
class ServerRow:
    service_name: str
    region: str
    status: str
    response_ms: int | None


def parse_servers(payload: Any) -> list[ServerRow]:
    if not isinstance(payload, dict) or "Error" in payload:
        raise ParseError("bad servers payload")
    rows = []
    for service, regions in payload.items():
        if not isinstance(regions, dict):
            continue
        for region, info in regions.items():
            if not isinstance(info, dict) or "Status" not in info:
                continue
            status = str(info["Status"]).upper()
            if status not in ("UP", "SLOW", "DOWN"):
                status = "UNKNOWN"
            ms = _int(info.get("ResponseTime"))
            if ms is not None and ms < 0:
                ms = None  # the real API uses negative values for "no response"
            rows.append(ServerRow(service[:64], region[:32], status, ms))
    return rows
