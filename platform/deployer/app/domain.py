"""Core types and the deployment state machine. No I/O."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Status(StrEnum):
    QUEUED = "queued"
    IN_PROGRESS = "in_progress"
    PAUSED = "paused"
    AWAITING_APPROVAL = "awaiting_approval"
    SUCCEEDED = "succeeded"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = {Status.SUCCEEDED, Status.ROLLED_BACK, Status.FAILED, Status.CANCELLED}

# Every legal status change. Anything else is a bug and is refused.
TRANSITIONS: dict[Status, set[Status]] = {
    Status.QUEUED: {Status.IN_PROGRESS, Status.CANCELLED, Status.FAILED},
    Status.IN_PROGRESS: {Status.PAUSED, Status.AWAITING_APPROVAL, Status.SUCCEEDED, Status.ROLLING_BACK, Status.FAILED},
    Status.PAUSED: {Status.IN_PROGRESS, Status.ROLLING_BACK},
    Status.AWAITING_APPROVAL: {Status.IN_PROGRESS, Status.ROLLING_BACK},
    Status.ROLLING_BACK: {Status.ROLLED_BACK, Status.FAILED},
}


class IllegalTransition(ValueError):
    pass


def check_transition(current: Status, target: Status) -> None:
    if current == target:
        return
    if target not in TRANSITIONS.get(current, set()):
        raise IllegalTransition(f"{current} -> {target} is not allowed")


@dataclass(frozen=True)
class Step:
    name: str
    weight: int
    hold_s: int
    approval: bool = False


def parse_steps(raw: Any) -> list[Step]:
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, list) or not data:
        raise ValueError("steps must be a non-empty list")
    steps = [
        Step(str(s["name"]), int(s["weight"]), int(s.get("hold_s", 0)), bool(s.get("approval", False)))
        for s in data
    ]
    weights = [s.weight for s in steps]
    if any(not 1 <= w <= 100 for w in weights):
        raise ValueError("weights must be between 1 and 100")
    if weights != sorted(weights):
        raise ValueError("weights must never decrease")
    if weights[-1] != 100:
        raise ValueError("the last step must be 100%")
    return steps


@dataclass(frozen=True)
class Check:
    id: int
    metric_name: str
    promql: str
    comparator: str          # lt | lte | gt | gte
    threshold: float
    compare_to_baseline: bool
    failure_limit: int
    # Ratio checks only: values at or below this always pass (11ms vs 5ms is
    # "2.2x slower" but harmless; tiny absolute values are mostly noise).
    min_observed: float | None = None


@dataclass
class Deployment:
    id: int
    release_id: int
    service_id: int
    service_name: str
    environment_id: int
    environment_name: str
    namespace: str
    requires_approval: bool
    version: str
    image: str
    strategy: str            # canary | rolling
    status: Status
    current_step: int
    current_weight: int
    is_hotfix: bool
    row_version: int
    steps: list[Step]
    checks: list[Check]
    controller_id: str | None = None
    previous_image: str | None = None
    baseline_version: str | None = None
    rollback_reason: str | None = None
    pr_number: int | None = None
    commit_sha: str | None = None
    triggered_by: str = "unknown"
    started_at: datetime | None = None
    extra: dict = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


@dataclass
class StepState:
    index: int
    status: str              # pending | running | passed | failed | skipped
    started_at: datetime | None
    finished_at: datetime | None


@dataclass
class Approval:
    id: int
    deployment_id: int
    approval_type: str       # promotion | freeze_override | rollback
    step_index: int | None
    decision: str            # pending | approved | rejected | expired
    requested_by: str
    requested_at: datetime
    decided_by: str | None = None
    comment: str | None = None


@dataclass
class Freeze:
    id: int
    name: str
    reason: str
    allow_hotfix: bool
