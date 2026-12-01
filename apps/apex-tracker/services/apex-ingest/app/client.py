"""HTTP client for the Apex Legends Status API with rate limiting, retries and metrics."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from prometheus_client import Counter, Histogram

from patchday_common.logging import log_extra

from .ratelimit import TokenBucket, backoff_delay, bad_backoff_delay

log = logging.getLogger("apex-ingest.client")

API_RESPONSES = Counter(
    "apex_api_responses_total", "Responses from the Apex API", ["endpoint", "status", "version"]
)
API_LATENCY = Histogram(
    "apex_api_request_seconds", "Apex API latency", ["endpoint", "version"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10),
)
RATE_WAIT = Counter("apex_api_ratelimit_wait_seconds_total", "Time spent waiting for our own rate limiter", ["version"])

RETRYABLE = {429, 500, 502, 503, 504}


class ApexApiError(RuntimeError):
    def __init__(self, endpoint: str, status: int | None, message: str) -> None:
        super().__init__(f"{endpoint}: {status} {message}")
        self.endpoint = endpoint
        self.status = status


class ApexClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        version: str,
        requests_per_second: float = 4.0,
        max_retries: int = 5,
        timeout_s: float = 10.0,
        bad_release: str = "",
        transport: httpx.BaseTransport | None = None,
        sleep=time.sleep,
    ) -> None:
        # The key goes in a header, never the URL: URLs end up in logs, proxies and browser history.
        self.http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport,
                                 headers={"Authorization": api_key})
        self.version = version
        self.bucket = TokenBucket(requests_per_second, sleep=sleep)
        self.max_retries = max_retries
        self.sleep = sleep
        self.no_backoff = bad_release == "no-backoff"
        self.backoff = bad_backoff_delay if self.no_backoff else backoff_delay
        self.requests_made = 0
        self.throttled = 0

    def get(self, endpoint: str, **params: Any) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        last_status: int | None = None
        for attempt in range(self.max_retries + 1):
            if not self.no_backoff:
                waited = self.bucket.acquire()   # BAD RELEASE no-backoff also skips our own limiter
                if waited:
                    RATE_WAIT.labels(self.version).inc(waited)
            start = time.perf_counter()
            try:
                resp = self.http.get(f"/{endpoint}", params=params)
                status = resp.status_code
            except httpx.HTTPError as exc:
                status, resp = None, None
                log.warning("apex api transport error", extra=log_extra(endpoint=endpoint, error=str(exc)))
            finally:
                API_LATENCY.labels(endpoint, self.version).observe(time.perf_counter() - start)
            self.requests_made += 1
            API_RESPONSES.labels(endpoint, str(status or "error"), self.version).inc()
            last_status = status

            if status is not None and status < 400:
                return resp.json()
            if status == 429:
                self.throttled += 1
            if status is not None and status not in RETRYABLE:
                # 4xx other than 429: retrying won't help (bad name, bad key)
                message = _error_message(resp)
                raise ApexApiError(endpoint, status, message)
            if attempt == self.max_retries:
                break
            retry_after = _retry_after(resp) if resp is not None else None
            delay = self.backoff(attempt, retry_after=retry_after)
            log.info("retrying apex api", extra=log_extra(endpoint=endpoint, status=status, attempt=attempt, delay=round(delay, 2)))
            if delay:
                self.sleep(delay)
        raise ApexApiError(endpoint, last_status, "retries exhausted")

    def close(self) -> None:
        self.http.close()


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _error_message(resp: httpx.Response | None) -> str:
    if resp is None:
        return "no response"
    try:
        body = resp.json()
        if isinstance(body, dict) and "Error" in body:
            return str(body["Error"])
    except ValueError:
        pass
    return resp.text[:200]
