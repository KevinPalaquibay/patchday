"""Prometheus metrics with a `version` label on everything.

The version label is what lets the deployer compare canary vs stable:
    error rate where version="3f9c2ab"  vs  version="a17d004"
"""

import time

from prometheus_client import Counter, Gauge, Histogram
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests",
    ["service", "version", "method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["service", "version", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
BUILD_INFO = Gauge("patchday_build_info", "Always 1; labels describe the build", ["service", "version", "bad_release"])


class MetricsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, service: str, version: str) -> None:
        super().__init__(app)
        self.service = service
        self.version = version

    async def dispatch(self, request: Request, call_next) -> Response:
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Use the route TEMPLATE (/players/{player_id}), never the raw path,
            # or every player id becomes a new time series.
            route_obj = request.scope.get("route")
            route = getattr(route_obj, "path", "unmatched")
            if route not in ("/metrics", "/healthz", "/readyz"):
                HTTP_REQUESTS.labels(self.service, self.version, request.method, route, str(status)).inc()
                HTTP_LATENCY.labels(self.service, self.version, route).observe(time.perf_counter() - start)
