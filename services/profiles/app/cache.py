"""Redis read-through cache that degrades gracefully.

If Redis is down, we log once and serve from MySQL. A cache outage should make
the service slower, never broken.
"""

import json
import logging
import time

from prometheus_client import Counter

log = logging.getLogger("profiles.cache")
CACHE = Counter("profiles_cache_requests_total", "Cache lookups", ["result", "version"])


class Cache:
    def __init__(self, url: str, version: str, ttl_s: int = 30) -> None:
        self.version = version
        self.ttl_s = ttl_s
        self.disabled_until = 0.0
        try:
            import redis

            self.client = redis.Redis.from_url(url, socket_timeout=0.2, socket_connect_timeout=0.2)
        except Exception:  # noqa: BLE001
            self.client = None

    def _available(self) -> bool:
        return self.client is not None and time.monotonic() >= self.disabled_until

    def _trip(self, exc: Exception) -> None:
        # Simple circuit breaker: stop trying for 30s after a failure
        log.warning("redis unavailable, bypassing cache for 30s: %s", exc)
        self.disabled_until = time.monotonic() + 30

    def get(self, key: str):
        if not self._available():
            CACHE.labels("bypass", self.version).inc()
            return None
        try:
            raw = self.client.get(key)
        except Exception as exc:  # noqa: BLE001
            self._trip(exc)
            CACHE.labels("error", self.version).inc()
            return None
        CACHE.labels("hit" if raw else "miss", self.version).inc()
        return json.loads(raw) if raw else None

    def set(self, key: str, value) -> None:
        if not self._available():
            return
        try:
            self.client.setex(key, self.ttl_s, json.dumps(value, default=str))
        except Exception as exc:  # noqa: BLE001
            self._trip(exc)

    def delete(self, key: str) -> None:
        if self._available():
            try:
                self.client.delete(key)
            except Exception as exc:  # noqa: BLE001
                self._trip(exc)

    def ping(self) -> bool:
        try:
            return bool(self.client and self.client.ping())
        except Exception:  # noqa: BLE001
            return False
