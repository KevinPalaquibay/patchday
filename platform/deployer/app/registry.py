"""Turn an app's service.yaml into rollout policies + health checks. Pure logic, no I/O.

This is the contract between PatchDay and the apps it deploys. An app only says
WHAT it is (name, web or worker, any extra checks). The platform owns HOW it is
rolled out (steps per environment, standard health checks). That keeps every
app consistent and means the platform has no app-specific code or seed data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .domain import parse_steps

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
COMPARATORS = {"lt", "lte", "gt", "gte"}

# Rollout steps by environment. Prod pauses for a human before 50%.
DEFAULT_STEPS = {
    "canary": {
        "staging": [
            {"name": "drop-in", "weight": 25, "hold_s": 60},
            {"name": "champion", "weight": 100, "hold_s": 0},
        ],
        "prod": [
            {"name": "drop-in", "weight": 10, "hold_s": 120},
            {"name": "mid-game", "weight": 50, "hold_s": 300, "approval": True},
            {"name": "champion", "weight": 100, "hold_s": 0},
        ],
    },
    # Workers have no traffic to split: swap the image, then watch it for 10 minutes.
    "rolling": {
        "staging": [{"name": "full-squad", "weight": 100, "hold_s": 300}],
        "prod": [{"name": "full-squad", "weight": 100, "hold_s": 600}],
    },
}

# Standard checks. {{namespace}}, {{service}}, {{version}} are filled in per rollout.
# `or vector(0)`: a healthy version has NO error series at all; without this it would read as "no data".
WEB_CHECKS = [
    {
        "metric": "error_rate",
        "promql": '(sum(rate(http_requests_total{namespace="{{namespace}}",service="{{service}}",version="{{version}}",status=~"5.."}[2m])) or vector(0)) / sum(rate(http_requests_total{namespace="{{namespace}}",service="{{service}}",version="{{version}}"}[2m]))',
        "comparator": "lt", "threshold": 0.01, "failure_limit": 2,
    },
    {
        "metric": "p99_latency_ratio",
        "promql": 'histogram_quantile(0.99, sum by (le) (rate(http_request_duration_seconds_bucket{namespace="{{namespace}}",service="{{service}}",version="{{version}}"}[2m])))',
        "comparator": "lt", "threshold": 1.5, "compare_to_baseline": True, "failure_limit": 2,
        "min_observed": 0.1,   # under 100 ms always passes: tiny absolute values are noise
    },
]
POD_RESTARTS = {
    "metric": "pod_restarts",
    # the restart counter has no version label, so join it to pod labels (kube-state-metrics allowlist)
    "promql": 'sum(increase(kube_pod_container_status_restarts_total{namespace="{{namespace}}"}[5m]) * on(namespace,pod) group_left() kube_pod_labels{namespace="{{namespace}}",label_app="{{service}}",label_version="{{version}}"})',
    "comparator": "lt", "threshold": 1, "failure_limit": 1,
}


class SpecError(ValueError):
    pass


@dataclass(frozen=True)
class Policy:
    environment: str
    strategy: str
    steps: list[dict]
    checks: list[dict]


def _check(raw: dict) -> dict:
    missing = {"metric", "promql", "comparator", "threshold"} - set(raw)
    if missing:
        raise SpecError(f"check is missing {sorted(missing)}")
    if raw["comparator"] not in COMPARATORS:
        raise SpecError(f"comparator must be one of {sorted(COMPARATORS)}")
    if "{{version}}" not in raw["promql"]:
        raise SpecError(f"check {raw['metric']}: promql must filter by {{{{version}}}} or it can't tell canary from stable")
    return {
        "metric": str(raw["metric"])[:64],
        "promql": str(raw["promql"]),
        "comparator": raw["comparator"],
        "threshold": float(raw["threshold"]),
        "compare_to_baseline": bool(raw.get("compare_to_baseline", False)),
        "failure_limit": int(raw.get("failure_limit", 2)),
        "min_observed": None if raw.get("min_observed") is None else float(raw["min_observed"]),
    }


def expand(spec: dict, environments: list[str]) -> tuple[dict, list[Policy]]:
    """Validate a service.yaml and return (service_row, one Policy per environment)."""
    name = spec.get("name", "")
    if not NAME_RE.match(name):
        raise SpecError("name must be lowercase letters, digits and dashes (e.g. 'profiles')")
    kind = spec.get("kind")
    if kind not in ("web", "worker"):
        raise SpecError("kind must be 'web' (HTTP service) or 'worker' (background job)")
    if not spec.get("rollout", True):
        raise SpecError(f"{name} has rollout: false (infrastructure for the app); it isn't deployed through PatchDay")

    strategy = "canary" if kind == "web" else "rolling"
    checks = ([*WEB_CHECKS, POD_RESTARTS] if kind == "web" else [POD_RESTARTS]) + list(spec.get("extra_checks") or [])
    checks = [_check(c) for c in checks]
    metrics = [c["metric"] for c in checks]
    if len(metrics) != len(set(metrics)):
        raise SpecError("two checks share a metric name")

    policies = []
    for env in environments:
        steps = (spec.get("steps") or {}).get(env) or DEFAULT_STEPS[strategy].get(env) or DEFAULT_STEPS[strategy]["prod"]
        parse_steps(steps)  # raises on bad weights
        policies.append(Policy(env, strategy, steps, checks))

    service = {
        "name": name,
        "app": str(spec.get("app", "unknown"))[:64],
        "repo": str(spec.get("repo", ""))[:255],
        "helm_chart": "deploy/helm/charts/patchday-service",
    }
    return service, policies
