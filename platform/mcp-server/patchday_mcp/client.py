"""Tiny HTTP client for the deployer API (stdlib only)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class DeployerError(RuntimeError):
    pass


class DeployerClient:
    def __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 15) -> None:
        self.base_url = (base_url or os.environ.get("PATCHDAY_URL", "http://localhost:30080")).rstrip("/")
        self.token = token if token is not None else os.environ.get("PATCHDAY_TOKEN", "")
        self.timeout = timeout

    def request(self, method: str, path: str, body: dict | None = None, **query: Any) -> Any:
        query = {k: v for k, v in query.items() if v is not None}
        url = f"{self.base_url}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            detail = err.read().decode(errors="replace")
            try:
                detail = json.loads(detail).get("detail", detail)
            except (ValueError, AttributeError):
                pass
            raise DeployerError(f"HTTP {err.code}: {detail}") from None
        except urllib.error.URLError as err:
            raise DeployerError(f"cannot reach deployer at {self.base_url}: {err.reason}") from None

    def get(self, path: str, **query: Any) -> Any:
        return self.request("GET", path, **query)

    def post(self, path: str, body: dict | None = None) -> Any:
        return self.request("POST", path, body or {})
