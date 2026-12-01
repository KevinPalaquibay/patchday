"""Mock of api.apexlegendsstatus.com for local dev, CI and load tests.

- Serves real recorded responses from fixtures/ when present (bridge_<name>.json, predator.json, ...)
- Otherwise generates deterministic synthetic data (app/synthetic.py)
- Enforces the same 5 requests/second limit per key, returning 429, so the
  ingest worker's backoff logic is exercised for real
- MOCK_LATENCY_MS / MOCK_ERROR_RATE let you simulate a slow or flaky upstream
"""

import asyncio
import json
import os
import random
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from . import synthetic

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
RATE_LIMIT_RPS = float(os.environ.get("MOCK_RATE_LIMIT_RPS", "5"))
LATENCY_MS = int(os.environ.get("MOCK_LATENCY_MS", "40"))
ERROR_RATE = float(os.environ.get("MOCK_ERROR_RATE", "0"))

app = FastAPI(title="Mock Apex Legends Status API")


class PerKeyLimiter:
    """Fixed one-second windows per key; good enough to produce realistic 429s."""

    def __init__(self, rps: float) -> None:
        self.rps = rps
        self.windows: dict[str, tuple[int, int]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        second = int(time.time())
        with self.lock:
            window, count = self.windows.get(key, (second, 0))
            if window != second:
                window, count = second, 0
            count += 1
            self.windows[key] = (window, count)
            return count <= self.rps


limiter = PerKeyLimiter(RATE_LIMIT_RPS)


def fixture(name: str) -> dict | None:
    path = FIXTURES / name
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


@app.middleware("http")
async def upstream_behaviour(request: Request, call_next):
    if request.url.path in ("/healthz",):
        return await call_next(request)
    key = request.query_params.get("auth") or request.headers.get("Authorization") or ""
    if not key:
        return JSONResponse({"Error": "Missing API key"}, status_code=403)
    if not limiter.allow(key):
        return JSONResponse({"Error": "Rate limit reached"}, status_code=429, headers={"Retry-After": "1"})
    if LATENCY_MS:
        await asyncio.sleep(random.uniform(0.5, 1.5) * LATENCY_MS / 1000)
    if ERROR_RATE and random.random() < ERROR_RATE:
        return JSONResponse({"Error": "Upstream failure (simulated)"}, status_code=502)
    return await call_next(request)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/bridge")
def bridge(
    platform: str = Query(...),
    player: str | None = None,
    uid: str | None = None,
):
    if not player and not uid:
        return JSONResponse({"Error": "player or uid required"}, status_code=400)
    name = player or f"uid_{uid}"
    recorded = fixture(f"bridge_{name.lower()}.json")
    if recorded is not None:
        return recorded
    if name.lower().startswith("notfound"):
        return JSONResponse({"Error": "Player not found. Try again?"}, status_code=404)
    return synthetic.bridge_payload(name, platform.upper())


@app.get("/predator")
def predator():
    return fixture("predator.json") or synthetic.predator_payload()


@app.get("/maprotation")
def maprotation(version: int = 1):
    data = fixture("maprotation.json") or synthetic.maprotation_payload()
    return data if version == 2 else data["battle_royale"]


@app.get("/servers")
def servers():
    return fixture("servers.json") or synthetic.servers_payload()


@app.get("/nametouid")
def nametouid(player: str, platform: str):
    payload = synthetic.bridge_payload(player, platform.upper())
    return {"name": player, "uid": payload["global"]["uid"], "platform": platform.upper()}
