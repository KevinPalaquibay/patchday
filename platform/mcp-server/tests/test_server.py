import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("mcp.server.mcpserver")

from patchday_mcp import server  # noqa: E402
from patchday_mcp.client import DeployerError  # noqa: E402


class FakeApi:
    def __init__(self):
        self.calls = []

    def get(self, path, **q):
        self.calls.append(("GET", path, q))
        if path.startswith("/deployments/"):
            return {"deployment": {"status": "rolled_back", "rollback_reason": "error_rate"},
                    "recent_results": [{"outcome": "fail", "metric_name": "error_rate"}, {"outcome": "pass", "metric_name": "p99"}]}
        return {"ok": True}

    def post(self, path, body=None):
        self.calls.append(("POST", path, body))
        return {"approval_id": 7, "status": "pending", "message": "A human must run: pdctl approve 7"}


def test_failed_checks_filters(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(server, "api", fake)
    out = json.loads(server.get_failed_checks(3))
    assert out["non_passing_results"] == [{"outcome": "fail", "metric_name": "error_rate"}]


def test_request_rollback_is_only_a_request(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(server, "api", fake)
    out = json.loads(server.request_rollback(3, "error_rate 8% at drop-in"))
    assert out["status"] == "pending" and "pdctl approve 7" in out["message"]


def test_errors_are_returned_not_raised(monkeypatch):
    class Down(FakeApi):
        def get(self, path, **q):
            raise DeployerError("cannot reach deployer")

    monkeypatch.setattr(server, "api", Down())
    assert server.list_deployments().startswith("error:")
