"""How a weight becomes reality. The engine only knows this interface."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from ..domain import Deployment

log = logging.getLogger("deployer.traffic")
KeepAlive = Callable[[], None]


class TrafficError(RuntimeError):
    pass


class TrafficManager(Protocol):
    def prepare(self, dep: Deployment) -> tuple[str | None, str | None]:
        """Inspect what's running now. Returns (previous_image, baseline_version)."""

    def apply_weight(self, dep: Deployment, weight: int, keepalive: KeepAlive) -> None:
        """Make `weight`% of traffic go to dep.version. Must be idempotent:
        after a crash, the new owner calls it again with the same weight."""

    def promote(self, dep: Deployment, keepalive: KeepAlive) -> None:
        """Make dep.version the new stable and remove the canary."""

    def rollback(self, dep: Deployment, keepalive: KeepAlive) -> None:
        """Send 100% of traffic back to the previous version. Idempotent."""

    def diagnostics(self, dep: Deployment) -> dict:
        """Facts for the AI explainer, collected BEFORE the canary is deleted. Best effort:
        {"logs": str, "pods": [{name, track, version, ready, restarts, last_termination, waiting}],
         "canary_pods": int, "stable_pods": int, "canary_share_percent": float}"""


class DryRunTraffic:
    """Logs what it would do. Used by docker-compose and tests."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def prepare(self, dep: Deployment) -> tuple[str | None, str | None]:
        self.calls.append(("prepare", dep.id))
        return f"patchday/{dep.service_name}:previous", "stable"

    def apply_weight(self, dep: Deployment, weight: int, keepalive: KeepAlive) -> None:
        self.calls.append(("weight", dep.id, weight))
        log.info("[dry-run] %s %s -> %d%%", dep.service_name, dep.version, weight)
        keepalive()

    def promote(self, dep: Deployment, keepalive: KeepAlive) -> None:
        self.calls.append(("promote", dep.id))
        log.info("[dry-run] promote %s %s", dep.service_name, dep.version)

    def rollback(self, dep: Deployment, keepalive: KeepAlive) -> None:
        self.calls.append(("rollback", dep.id))
        log.info("[dry-run] rollback %s %s", dep.service_name, dep.version)

    def diagnostics(self, dep: Deployment) -> dict:
        return {"logs": "(dry-run: no pod logs)", "pods": [], "canary_pods": None, "stable_pods": None,
                "canary_share_percent": float(dep.current_weight)}
