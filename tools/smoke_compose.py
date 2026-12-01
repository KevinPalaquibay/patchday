#!/usr/bin/env python3
"""Smoke test against `docker compose up`: real HTTP, real MySQL, real ingest loop.

Checks: health of every service -> add players -> ingest polls the mock API ->
profiles/leaderboard/predator/maps return data -> matchmaking forms a lobby ->
the deployer (dry-run) takes a release through every canary step to 'succeeded',
and a second deploy of the same service waits for the lock.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid

PROFILES, LEADERBOARD, MATCH, DEPLOYER = (f"http://localhost:{p}" for p in (8001, 8002, 8003, 8080))
TOKEN = "dev-admin-token"
failures: list[str] = []


def call(method: str, url: str, body: dict | None = None, token: str | None = None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode(errors="replace")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as err:
        return 0, str(err)


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  {'✔' if ok else '✘'} {name}{'' if ok else '  -> ' + detail[:300]}")
    if not ok:
        failures.append(name)
    return ok


def wait_for(name: str, fn, timeout: float, interval: float = 3.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(interval)
    check(name, False, f"timed out after {timeout:.0f}s (last: {last})")
    return None


def main() -> int:
    print("  waiting for services to start...")
    for name, base in (("profiles", PROFILES), ("leaderboard", LEADERBOARD), ("matchmaking", MATCH), ("deployer", DEPLOYER)):
        ok = wait_for(f"{name} ready", lambda b=base: call("GET", f"{b}/readyz")[0] == 200, 180)
        if ok:
            check(f"{name} /readyz", True)
    if failures:
        return 1

    # players -> ingest -> stats
    ids = []
    # 40 players: synthetic RP is spread over ~24k, so we need a dense queue for 6 to land within one RP band
    for i in range(40):
        status, body = call("POST", f"{PROFILES}/players", {"player_name": f"smoke{uuid.uuid4().hex[:6]}{i}", "platform": "PC"})
        if status == 201:
            ids.append(body["id"])
    check("add 40 players", len(ids) == 40, f"got {len(ids)}")

    def stats_arrived():
        s, b = call("GET", f"{PROFILES}/players/{ids[-1]}")
        return s == 200 and b["player"]["rank_score"] is not None and b

    profile = wait_for("ingest polled the mock API (stats arrived)", stats_arrived, 150, 5)
    if profile:
        check("ingest polled the mock API (stats arrived)", True)
        check("profile has per-legend stats", bool(profile["legends"]), "empty legends")

    s, b = call("GET", f"{PROFILES}/players/{ids[0]}/history?days=1")
    check("history endpoint", s == 200, str(b))

    board = wait_for("leaderboard rebuilt", lambda: (lambda r: r[0] == 200 and r[1]["entries"] and r[1])(call("GET", f"{LEADERBOARD}/leaderboards/rp")), 120, 5)
    if board:
        check("leaderboard rebuilt", True)
    for path in ("/predator?platform=PC", "/maps", "/status"):
        s, b = call("GET", f"{LEADERBOARD}{path}")
        check(f"leaderboard {path}", s == 200, str(b))

    # matchmaking: at least one lobby of 6 should form
    tickets = []
    for pid in ids:
        s, b = call("POST", f"{MATCH}/queue", {"player_id": pid, "region": "US-East", "game_mode": "ranked"})
        if s == 202:
            tickets.append(b["ticket_id"])
    check("enqueue players", len(tickets) == len(ids), f"{len(tickets)} tickets")

    def some_matched():
        return sum(1 for t in tickets if call("GET", f"{MATCH}/queue/{t}")[1]["status"] == "matched") >= 6

    if wait_for("matchmaking formed a lobby", some_matched, 120, 3):
        check("matchmaking formed a lobby", True)

    # deployer: full rollout in dry-run mode
    version = f"smoke{uuid.uuid4().hex[:6]}"
    req = {"service": "profiles", "environment": "staging", "version": version, "image": f"patchday/profiles:{version}",
           "commit_sha": uuid.uuid4().hex[:12], "author": "smoke"}
    s, b = call("POST", f"{DEPLOYER}/deployments", req, TOKEN)
    if check("deployer accepted release", s == 202, str(b)):
        dep_id = b["deployment_id"]
        req2 = {**req, "version": version + "b", "image": f"patchday/profiles:{version}b"}
        s2, b2 = call("POST", f"{DEPLOYER}/deployments", req2, TOKEN)
        check("second deploy is queued behind the first", s2 == 202 and any("queued behind" in n for n in b2.get("notes", [])), str(b2))

        def finished():
            s, d = call("GET", f"{DEPLOYER}/deployments/{dep_id}", token=TOKEN)
            return s == 200 and d["deployment"]["status"] in ("succeeded", "rolled_back", "failed") and d

        result = wait_for("rollout finished", finished, 240, 5)
        if result:
            check("rollout succeeded through every step", result["deployment"]["status"] == "succeeded",
                  f"{result['deployment']['status']}: {result['deployment'].get('rollback_reason')}")
            check("analysis results recorded", bool(result["recent_results"]), "none")
            check("audit timeline recorded", len(result["timeline"]) >= 4, str(len(result["timeline"])))

        s, b = call("GET", f"{DEPLOYER}/deployments", token="wrong-token")
        check("API rejects a bad token", s == 401, str(s))

    print()
    if failures:
        print(f"  {len(failures)} smoke check(s) failed. Logs: docker compose logs <service> --tail=100")
        return 1
    print("  all smoke checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
