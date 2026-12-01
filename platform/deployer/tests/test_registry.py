from pathlib import Path

import pytest

from app.registry import SpecError, expand

REPO = Path(__file__).resolve().parents[3]


def test_web_service_gets_canary_and_standard_checks():
    service, policies = expand({"name": "profiles", "app": "apex-tracker", "kind": "web"}, ["staging", "prod"])
    assert service["app"] == "apex-tracker"
    prod = next(p for p in policies if p.environment == "prod")
    assert prod.strategy == "canary"
    assert [s["name"] for s in prod.steps] == ["drop-in", "mid-game", "champion"]
    assert prod.steps[1]["approval"] is True
    assert {c["metric"] for c in prod.checks} == {"error_rate", "p99_latency_ratio", "pod_restarts"}
    p99 = next(c for c in prod.checks if c["metric"] == "p99_latency_ratio")
    assert p99["min_observed"] == 0.1 and p99["compare_to_baseline"]


def test_worker_gets_rolling_and_extra_checks():
    spec = {"name": "apex-ingest", "kind": "worker", "extra_checks": [
        {"metric": "parse_errors", "promql": 'x{version="{{version}}"}', "comparator": "lt", "threshold": 1}]}
    _, policies = expand(spec, ["prod"])
    assert policies[0].strategy == "rolling"
    assert {c["metric"] for c in policies[0].checks} == {"pod_restarts", "parse_errors"}


@pytest.mark.parametrize("bad", [
    {"name": "Bad Name", "kind": "web"},
    {"name": "svc", "kind": "lambda"},
    {"name": "svc", "kind": "web", "extra_checks": [{"metric": "x", "promql": "no_version_filter", "comparator": "lt", "threshold": 1}]},
    {"name": "svc", "kind": "web", "extra_checks": [{"metric": "error_rate", "promql": '{version="{{version}}"}', "comparator": "lt", "threshold": 1}]},
    {"name": "svc", "kind": "web", "rollout": False},
])
def test_invalid_specs_rejected(bad):
    with pytest.raises(SpecError):
        expand(bad, ["prod"])


def test_repo_service_files_are_valid():
    """Every service.yaml in apps/ that is deployed through PatchDay must expand cleanly."""
    yaml = pytest.importorskip("yaml")
    files = sorted(REPO.glob("apps/*/services/*/service.yaml"))
    assert files, "expected service.yaml files under apps/"
    for path in files:
        spec = yaml.safe_load(path.read_text())
        if spec.get("rollout", True):
            expand(spec, ["staging", "prod"])
