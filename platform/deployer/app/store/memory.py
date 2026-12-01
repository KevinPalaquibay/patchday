"""In-memory Store for unit tests. Mirrors MySQLStore semantics, including
optimistic locking and lease expiry, so engine tests exercise real behaviour."""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..analysis.evaluator import CheckResult, Outcome
from ..domain import TERMINAL, Approval, Deployment, Freeze, Status, StepState, check_transition


@dataclass
class _Lock:
    deployment_id: int
    holder: str
    expires_at: datetime


@dataclass
class MemoryStore:
    clock: callable
    deployments: dict[int, Deployment] = field(default_factory=dict)
    owners: dict[int, tuple[str, datetime]] = field(default_factory=dict)
    locks: dict[tuple[int, int], _Lock] = field(default_factory=dict)
    freezes: list[tuple[Freeze, int, datetime, datetime]] = field(default_factory=list)
    approvals: list[Approval] = field(default_factory=list)
    steps: dict[tuple[int, int], StepState] = field(default_factory=dict)
    results: list[tuple[int, int, int, Outcome, datetime, str]] = field(default_factory=list)
    audit_log: list[tuple] = field(default_factory=list)
    succeeded_releases: dict[tuple[int, int], int] = field(default_factory=dict)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1))

    # -- test helpers ------------------------------------------------------
    def add(self, dep: Deployment) -> Deployment:
        self.deployments[dep.id] = dep
        return dep

    def actions(self) -> list[str]:
        return [entry[2] for entry in self.audit_log]

    # -- ownership -----------------------------------------------------------
    def claim(self, controller_id: str, stale_after_s: int, limit: int) -> list[int]:
        now = self.clock()
        claimed = []
        for dep in sorted(self.deployments.values(), key=lambda d: d.id):
            if dep.status in TERMINAL:
                continue
            owner = self.owners.get(dep.id)
            if owner is None or owner[0] == controller_id or (now - owner[1]).total_seconds() > stale_after_s:
                self.owners[dep.id] = (controller_id, now)
                dep.controller_id = controller_id
                claimed.append(dep.id)
            if len(claimed) >= limit:
                break
        return claimed

    def heartbeat(self, deployment_id: int, controller_id: str) -> bool:
        owner = self.owners.get(deployment_id)
        if owner is None or owner[0] != controller_id:
            return False
        self.owners[deployment_id] = (controller_id, self.clock())
        return True

    def load(self, deployment_id: int) -> Deployment:
        return copy.deepcopy(self.deployments[deployment_id])

    def transition(self, dep: Deployment, to: Status, **fields) -> bool:
        stored = self.deployments[dep.id]
        if stored.row_version != dep.row_version:
            return False
        check_transition(stored.status, to)
        stored.status = to
        for key, value in fields.items():
            if hasattr(stored, key):
                setattr(stored, key, value)
            else:
                stored.extra[key] = value
        stored.row_version += 1
        dep.__dict__.update(copy.deepcopy(stored).__dict__)
        return True

    # -- locks ---------------------------------------------------------------
    def acquire_lock(self, dep: Deployment, holder: str, lease_s: int) -> bool:
        key = (dep.service_id, dep.environment_id)
        now = self.clock()
        lock = self.locks.get(key)
        if lock is None or lock.expires_at < now or lock.deployment_id == dep.id:
            self.locks[key] = _Lock(dep.id, holder, now + timedelta(seconds=lease_s))
            return True
        return False

    def renew_lock(self, dep: Deployment, holder: str, lease_s: int) -> bool:
        lock = self.locks.get((dep.service_id, dep.environment_id))
        if lock and lock.deployment_id == dep.id:
            lock.holder = holder
            lock.expires_at = self.clock() + timedelta(seconds=lease_s)
            return True
        return False

    def release_lock(self, dep: Deployment) -> None:
        key = (dep.service_id, dep.environment_id)
        if key in self.locks and self.locks[key].deployment_id == dep.id:
            del self.locks[key]

    # -- policy --------------------------------------------------------------
    def active_freezes(self, dep: Deployment, now: datetime) -> list[Freeze]:
        return [f for f, env, start, end in self.freezes if env == dep.environment_id and start <= now <= end]

    def find_approval(self, dep: Deployment, approval_type: str, step_index: int | None) -> Approval | None:
        matches = [a for a in self.approvals if a.deployment_id == dep.id and a.approval_type == approval_type and a.step_index == step_index]
        return copy.deepcopy(matches[-1]) if matches else None

    def create_approval(self, dep: Deployment, approval_type: str, step_index: int | None, requested_by: str) -> Approval:
        approval = Approval(next(self._ids), dep.id, approval_type, step_index, "pending", requested_by, self.clock())
        self.approvals.append(approval)
        return copy.deepcopy(approval)

    def expire_approval(self, approval: Approval) -> None:
        for a in self.approvals:
            if a.id == approval.id and a.decision == "pending":
                a.decision = "expired"

    def expire_open_approvals(self, dep: Deployment) -> int:
        n = 0
        for a in self.approvals:
            if a.deployment_id == dep.id and a.decision == "pending":
                a.decision, n = "expired", n + 1
        return n

    def approved_rollback_request(self, dep: Deployment) -> Approval | None:
        for a in self.approvals:
            if a.deployment_id == dep.id and a.approval_type == "rollback" and a.decision == "approved":
                return copy.deepcopy(a)
        return None

    def decide(self, approval_id: int, decision: str, by: str = "kevin", comment: str | None = None) -> None:
        """Test helper standing in for POST /approvals/{id}/approve."""
        for a in self.approvals:
            if a.id == approval_id:
                a.decision, a.decided_by, a.comment = decision, by, comment

    # -- steps & analysis ------------------------------------------------------
    def ensure_steps(self, dep: Deployment) -> None:
        for i in range(len(dep.steps)):
            self.steps.setdefault((dep.id, i), StepState(i, "pending", None, None))

    def step_state(self, dep: Deployment, index: int) -> StepState:
        return copy.deepcopy(self.steps[(dep.id, index)])

    def set_step(self, dep: Deployment, index: int, status: str, now: datetime) -> None:
        state = self.steps[(dep.id, index)]
        state.status = status
        if status == "running" and state.started_at is None:
            state.started_at = now
        if status in ("passed", "failed", "skipped"):
            state.finished_at = now

    def record_results(self, dep: Deployment, index: int, results: list[CheckResult], now: datetime) -> None:
        for r in results:
            self.results.append((dep.id, index, r.check.id, r.outcome, now, r.detail))

    def outcome_history(self, dep: Deployment, index: int, check_id: int) -> list[Outcome]:
        return [o for d, i, c, o, _, _ in self.results if d == dep.id and i == index and c == check_id]

    def last_evaluated_at(self, dep: Deployment, index: int) -> datetime | None:
        times = [t for d, i, _, _, t, _ in self.results if d == dep.id and i == index]
        return max(times) if times else None

    # -- history ---------------------------------------------------------------
    def previous_succeeded_release(self, dep: Deployment) -> int | None:
        return self.succeeded_releases.get((dep.service_id, dep.environment_id))

    def audit(self, actor: str, actor_type: str, action: str, deployment_id: int | None, payload: dict | None = None) -> None:
        self.audit_log.append((actor, actor_type, action, deployment_id, payload or {}))
