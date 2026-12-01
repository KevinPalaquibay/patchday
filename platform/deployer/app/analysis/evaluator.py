"""Turn a metric value into pass / fail / inconclusive. No I/O.

The most important design decision lives here: when we CAN'T measure health
(Prometheus down, no traffic yet, NaN), the answer is "inconclusive", never
"pass". A rollout that can't prove it's healthy doesn't get promoted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from ..domain import Check


class Outcome(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class CheckResult:
    check: Check
    outcome: Outcome
    observed: float | None
    baseline: float | None
    detail: str


def render(promql: str, service: str, version: str, namespace: str = "") -> str:
    """Fill {{namespace}} / {{service}} / {{version}}. Values come from our own DB,
    but we still refuse quotes/braces so a weird version string can't rewrite the query."""
    for value in (service, version, namespace):
        if any(ch in value for ch in '"{}\\\n'):
            raise ValueError(f"unsafe label value {value!r}")
    return promql.replace("{{namespace}}", namespace).replace("{{service}}", service).replace("{{version}}", version)


def _compare(value: float, comparator: str, threshold: float) -> bool:
    match comparator:
        case "lt":
            return value < threshold
        case "lte":
            return value <= threshold
        case "gt":
            return value > threshold
        case "gte":
            return value >= threshold
    raise ValueError(f"unknown comparator {comparator}")


def _usable(value: float | None) -> bool:
    return value is not None and not math.isnan(value) and not math.isinf(value)


def evaluate(check: Check, observed: float | None, baseline: float | None = None, error: str | None = None) -> CheckResult:
    if error:
        return CheckResult(check, Outcome.INCONCLUSIVE, None, None, f"metrics unavailable: {error}")
    if not _usable(observed):
        return CheckResult(check, Outcome.INCONCLUSIVE, None, baseline, "no data for canary yet")

    if check.compare_to_baseline:
        if not _usable(baseline):
            return CheckResult(check, Outcome.INCONCLUSIVE, observed, None, "no baseline data")
        if check.min_observed is not None and observed <= check.min_observed:
            return CheckResult(check, Outcome.PASS, observed, baseline,
                               f"{check.metric_name}: canary {observed:.4g} is under the {check.min_observed:g} floor (stable {baseline:.4g})")
        if baseline == 0:
            ratio = 1.0 if observed == 0 else math.inf
        else:
            ratio = observed / baseline
        passed = _compare(ratio, check.comparator, check.threshold)
        detail = f"{check.metric_name}: canary {observed:.4g} vs stable {baseline:.4g} = {ratio:.2f}x (limit {check.comparator} {check.threshold:g}x)"
    else:
        passed = _compare(observed, check.comparator, check.threshold)
        detail = f"{check.metric_name}: {observed:.4g} (limit {check.comparator} {check.threshold:g})"

    return CheckResult(check, Outcome.PASS if passed else Outcome.FAIL, observed, baseline, detail)


def consecutive_failures(history: list[Outcome]) -> int:
    """history is oldest -> newest. Inconclusive results neither count nor reset."""
    count = 0
    for outcome in reversed(history):
        if outcome == Outcome.FAIL:
            count += 1
        elif outcome == Outcome.PASS:
            break
    return count
