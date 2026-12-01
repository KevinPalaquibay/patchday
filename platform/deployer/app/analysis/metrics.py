"""Metric sources for analysis: Prometheus for real, fakes for tests/compose."""

from __future__ import annotations

import math
from typing import Protocol


class MetricsUnavailable(RuntimeError):
    pass


class MetricsSource(Protocol):
    def query(self, promql: str) -> float | None:
        """Instant query returning one number, or None if the result is empty."""


class PrometheusMetrics:
    def __init__(self, base_url: str, timeout_s: float = 5.0) -> None:
        import httpx

        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)

    def query(self, promql: str) -> float | None:
        try:
            resp = self.http.get("/api/v1/query", params={"query": promql})
            resp.raise_for_status()
            body = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise MetricsUnavailable(str(exc)) from exc
        if body.get("status") != "success":
            raise MetricsUnavailable(body.get("error", "query failed"))
        result = body["data"]["result"]
        if not result:
            return None
        # Our queries aggregate with sum()/histogram_quantile -> a single series
        value = float(result[0]["value"][1])
        return None if math.isnan(value) else value


class StaticMetrics:
    """Returns canned values by metric substring. `always-pass` mode for compose demos."""

    def __init__(self, values: dict[str, float | None] | None = None, default: float | None = 0.0) -> None:
        self.values = values or {}
        self.default = default
        self.queries: list[str] = []

    def query(self, promql: str) -> float | None:
        self.queries.append(promql)
        for needle, value in self.values.items():
            if needle in promql:
                return value
        return self.default
