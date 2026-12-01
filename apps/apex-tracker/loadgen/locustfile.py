"""Traffic for PatchDay so canary checks have something to measure.

    make loadgen                          # steady traffic
    make loadgen SHAPE=patch_day_spike    # quiet -> huge spike at "patch release" -> settles
    make loadgen SHAPE=map_rotation_surge # bursts every few minutes like a map change

Hits prod's NodePorts on localhost: profiles :30081, leaderboard :30082.
"""

from __future__ import annotations

import os
import random

from locust import HttpUser, LoadTestShape, between, task

PROFILES = os.environ.get("PROFILES_URL", "http://localhost:30081")
LEADERBOARD = os.environ.get("LEADERBOARD_URL", "http://localhost:30082")
_player_ids: list[int] = []


def player_ids(client) -> list[int]:
    if not _player_ids:
        with client.get(f"{PROFILES}/players", name="/players", catch_response=True) as resp:
            if resp.ok:
                _player_ids.extend(p["id"] for p in resp.json()["players"])
                resp.success()
    return _player_ids


class Player(HttpUser):
    """A player checking their stats and the leaderboard between matches."""

    host = PROFILES
    wait_time = between(0.5, 2.0)

    @task(5)
    def my_profile(self):
        ids = player_ids(self.client)
        if ids:
            self.client.get(f"{PROFILES}/players/{random.choice(ids)}", name="/players/{id}")

    @task(2)
    def my_history(self):
        ids = player_ids(self.client)
        if ids:
            self.client.get(f"{PROFILES}/players/{random.choice(ids)}/history?days=7", name="/players/{id}/history")

    @task(4)
    def leaderboard(self):
        self.client.get(f"{LEADERBOARD}/leaderboards/{random.choice(['rp', 'rp', 'kills', 'damage'])}", name="/leaderboards/{board}")

    @task(1)
    def predator_and_maps(self):
        self.client.get(f"{LEADERBOARD}/predator?platform={random.choice(['PC', 'PS4', 'X1'])}", name="/predator")
        self.client.get(f"{LEADERBOARD}/maps", name="/maps")


class _Shape(LoadTestShape):
    """Selected with LOAD_SHAPE=...; returns (users, spawn_rate) per second of runtime."""

    stages: list[tuple[int, int]] = []   # (until_second, users)

    def tick(self):
        t = self.get_run_time()
        for until, users in self.stages:
            if t < until:
                return users, max(1, users // 5)
        return self.after(t)

    def after(self, t):
        return None   # stop


class Steady(_Shape):
    def tick(self):
        return 30, 10


class PatchDaySpike(_Shape):
    stages = [(120, 10), (180, 80), (600, 120), (900, 50)]


class MapRotationSurge(_Shape):
    def tick(self):
        t = int(self.get_run_time())
        return (90, 30) if (t % 300) < 60 else (20, 10)


_SHAPES = {"steady": Steady, "patch_day_spike": PatchDaySpike, "map_rotation_surge": MapRotationSurge}
# Locust picks up exactly one LoadTestShape subclass defined at module level.
SelectedShape = type("SelectedShape", (_SHAPES[os.environ.get("LOAD_SHAPE", "steady")],), {})
del Steady, PatchDaySpike, MapRotationSurge, _Shape
