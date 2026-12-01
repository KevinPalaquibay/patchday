#!/usr/bin/env python3
"""Start tracking the players in apps/apex-tracker/players.yaml (through the profiles API).

    python apps/apex-tracker/tools/seed_players.py --profiles-url http://localhost:30081 --file apps/apex-tracker/players.yaml

apex-ingest resolves each player's UID on its first poll.
Uses only the standard library (plus PyYAML if installed; falls back to a tiny parser).
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path


def load_players(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml

        data = yaml.safe_load(text)
        return data["players"]
    except ImportError:
        players, current = [], None
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].rstrip()
            if line.strip().startswith("- "):
                current = {}
                players.append(current)
                line = line.replace("- ", "", 1)
            if ":" in line and current is not None:
                key, value = (part.strip() for part in line.split(":", 1))
                if key != "players":
                    current[key] = {"true": True, "false": False}.get(value.lower(), value.strip("'\""))
        return players


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profiles-url", default="http://localhost:8001")
    parser.add_argument("--file", type=Path, default=Path("apps/apex-tracker/players.yaml"))
    args = parser.parse_args()

    if not args.file.exists():
        print(f"{args.file} not found. Copy apps/apex-tracker/players.example.yaml to players.yaml next to it and edit it.")
        return 1

    for player in load_players(args.file):
        body = json.dumps(
            {
                "player_name": player["name"],
                "platform": player["platform"],
                "is_pro": bool(player.get("is_pro", False)),
            }
        ).encode()
        req = urllib.request.Request(
            f"{args.profiles_url}/players", data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                print(f"added   {player['name']} ({player['platform']}) -> id {json.load(resp)['id']}")
        except urllib.error.HTTPError as err:
            if err.code == 409:
                print(f"exists  {player['name']} ({player['platform']})")
            else:
                print(f"FAILED  {player['name']}: HTTP {err.code} {err.read().decode()[:200]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
