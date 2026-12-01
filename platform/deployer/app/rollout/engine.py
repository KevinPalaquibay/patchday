"""The rollout engine: drives one deployment through its steps.

Design rules (each one is an interview answer):
  * Every tick reloads state from the DB and does ONE small unit of work.
    That makes the engine resumable: if this pod dies, another replica claims
    the deployment (stale heartbeat) and continues from the same row.
  * Every status change goes through optimistic locking (row_version). If the
    API paused the rollout a millisecond ago, our transition fails and the
    next tick sees 'paused'.
  * Traffic changes are idempotent ("make it 50%"), never relative ("add 40%").
  * Unknown health is not good health: inconclusive checks block promotion.
  * Rolling back is always allowed and is retried until it works.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime


from ..analysis.evaluator import CheckResult, Outcome, consecutive_failures, evaluate, render
from ..analysis.metrics import MetricsSource, MetricsUnavailable
from ..domain import Deployment, Status
from ..integrations.traffic import TrafficError, TrafficManager
from ..observability import Counter, Gauge
from ..policy.rules import freeze_decision
from ..store.base import Store

log = logging.getLogger("deployer.engine")

OUTCOMES = Counter("patchday_deployments_finished_total", "Finished deployments", ["service", "environment", "outcome"])
EVALS = Counter("patchday_analysis_evaluations_total", "Check evaluations", ["service", "metric", "outcome"])
WEIGHT = Gauge("patchday_canary_weight", "Current canary weight", ["service", "environment"])


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class LostOwnership(RuntimeError):
    pass


@dataclass
class EngineConfig:
    controller_id: str
    eval_interval_s: int = 30
    lease_s: int = 60
    stale_after_s: int = 90
    approval_timeout_s: int = 7200
    inconclusive_grace_s: int = 180
    max_rollback_attempts: int = 10
    tick_s: float = 5.0
    max_concurrent: int = 4


# on_finished(deployment, outcome, diagnostics): diagnostics are collected before the
# canary is removed (pods, OOMKilled status, logs, real traffic share), or None on success.
FinishedHook = Callable[[Deployment, str, dict | None], None]


class RolloutEngine:
    def __init__(
        self,
        store: Store,
        traffic: TrafficManager,
        metrics: MetricsSource,
        cfg: EngineConfig,
        clock: Callable[[], datetime] = utcnow,
        on_finished: FinishedHook | None = None,
    ) -> None:
        self.store = store
        self.traffic = traffic
        self.metrics = metrics
        self.cfg = cfg
        self.clock = clock
        self.on_finished = on_finished
        self._waits_noted: set[tuple[int, str]] = set()
        self._rollback_attempts: dict[int, int] = {}

    # ------------------------------------------------------------------ public
    def tick(self, deployment_id: int) -> Deployment:
        dep = self.store.load(deployment_id)
        if dep.terminal:
            return dep
        if not self.store.heartbeat(dep.id, self.cfg.controller_id):
            raise LostOwnership(f"deployment {dep.id} is owned by another controller")
        if dep.status != Status.QUEUED:
            self.store.renew_lock(dep, self.cfg.controller_id, self.cfg.lease_s)

        if dep.status in (Status.IN_PROGRESS, Status.PAUSED, Status.AWAITING_APPROVAL):
            request = self.store.approved_rollback_request(dep)
            if request is not None:
                who = request.decided_by or request.requested_by
                self._begin_rollback(dep, f"manual rollback requested by {request.requested_by} (approved by {who})", actor=who)
                return dep

        match dep.status:
            case Status.QUEUED:
                self._start(dep)
            case Status.IN_PROGRESS:
                self._run_step(dep)
            case Status.AWAITING_APPROVAL:
                self._wait_for_approval(dep)
            case Status.ROLLING_BACK:
                self._finish_rollback(dep)
            case Status.PAUSED:
                pass  # a human paused it; only resume/rollback (via API) moves it on
        return dep

    def drive(self, deployment_id: int, stop: threading.Event, sleep: Callable[[float], None] | None = None) -> None:
        sleep = sleep or (lambda s: stop.wait(s))
        while not stop.is_set():
            try:
                dep = self.tick(deployment_id)
                if dep.terminal:
                    return
            except LostOwnership as exc:
                log.warning(str(exc))
                return
            except Exception:  # noqa: BLE001 - keep driving; state is in the DB
                log.exception("tick failed for deployment %s", deployment_id)
            sleep(self.cfg.tick_s)

    # ------------------------------------------------------------------ phases
    def _start(self, dep: Deployment) -> None:
        now = self.clock()
        decision = freeze_decision(self.store.active_freezes(dep, now), dep.is_hotfix)
        if decision.blocked:
            self._note_wait(dep, "freeze", decision.message)
            return
        if decision.needs_override:
            approval = self.store.find_approval(dep, "freeze_override", None)
            if approval is None:
                approval = self.store.create_approval(dep, "freeze_override", None, dep.triggered_by)
                self._audit("approval.requested", dep, {"type": "freeze_override", "approval_id": approval.id, "reason": decision.message})
            if approval.decision == "pending":
                self._note_wait(dep, "freeze_override", decision.message)
                return
            if approval.decision != "approved":
                self.store.transition(dep, Status.CANCELLED, finished_at=now, rollback_reason=f"freeze override {approval.decision}")
                self.store.expire_open_approvals(dep)
                self._audit("deployment.cancelled", dep, {"reason": "freeze override not approved"})
                return

        if not self.store.acquire_lock(dep, self.cfg.controller_id, self.cfg.lease_s):
            self._note_wait(dep, "lock", f"another deployment of {dep.service_name} to {dep.environment_name} is running")
            return

        try:
            previous_image, baseline_version = self.traffic.prepare(dep)
        except TrafficError as exc:
            self.store.transition(dep, Status.FAILED, finished_at=now, rollback_reason=f"could not inspect current state: {exc}")
            self.store.release_lock(dep)
            self.store.expire_open_approvals(dep)
            self._audit("deployment.failed", dep, {"error": str(exc)})
            return

        self.store.ensure_steps(dep)
        ok = self.store.transition(
            dep,
            Status.IN_PROGRESS,
            started_at=now,
            current_step=0,
            previous_image=previous_image,
            baseline_version=baseline_version,
            previous_release_id=self.store.previous_succeeded_release(dep),
        )
        if ok:
            self._audit("deployment.started", dep, {"previous_image": previous_image, "baseline_version": baseline_version})

    def _run_step(self, dep: Deployment) -> None:
        index = dep.current_step
        step = dep.steps[index]
        state = self.store.step_state(dep, index)
        now = self.clock()

        if state.status == "pending":
            if step.approval and dep.requires_approval:
                approval = self.store.find_approval(dep, "promotion", index)
                if approval is None or approval.decision == "pending":
                    if approval is None:
                        approval = self.store.create_approval(dep, "promotion", index, "deployer")
                        self._audit("approval.requested", dep, {"type": "promotion", "step": step.name, "approval_id": approval.id})
                    self.store.transition(dep, Status.AWAITING_APPROVAL)
                    return
                if approval.decision != "approved":
                    self._begin_rollback(dep, f"promotion to '{step.name}' was {approval.decision} by {approval.decided_by or 'timeout'}")
                    return
            try:
                self.traffic.apply_weight(dep, step.weight, self._keepalive(dep))
            except TrafficError as exc:
                self._begin_rollback(dep, f"could not shift traffic to {step.weight}%: {exc}")
                return
            self.store.set_step(dep, index, "running", now)
            self.store.transition(dep, Status.IN_PROGRESS, current_weight=step.weight)
            WEIGHT.labels(dep.service_name, dep.environment_name).set(step.weight)
            self._audit("step.started", dep, {"step": step.name, "weight": step.weight})
            return

        if state.status == "passed":
            # Step finished but advancing lost a race (e.g. a pause). Finish the move now.
            if index == len(dep.steps) - 1:
                self._promote(dep)
            else:
                self.store.transition(dep, Status.IN_PROGRESS, current_step=index + 1)
            return
        if state.status != "running":
            return

        if self._evaluate_if_due(dep, index, now):
            return  # rolled back

        elapsed = (now - state.started_at).total_seconds() if state.started_at else 0
        if elapsed < step.hold_s:
            return

        latest = {c.metric_name: (self.store.outcome_history(dep, index, c.id) or [None])[-1] for c in dep.checks}
        if all(outcome == Outcome.PASS for outcome in latest.values()):
            self.store.set_step(dep, index, "passed", now)
            self._audit("step.passed", dep, {"step": step.name, "weight": step.weight})
            if index == len(dep.steps) - 1:
                self._promote(dep)
            else:
                self.store.transition(dep, Status.IN_PROGRESS, current_step=index + 1)
            return

        if elapsed >= step.hold_s + self.cfg.inconclusive_grace_s:
            unknown = sorted(name for name, outcome in latest.items() if outcome != Outcome.PASS)
            self._begin_rollback(dep, f"could not verify health at '{step.name}' ({step.weight}%): no passing result for {', '.join(unknown)}")

    def _wait_for_approval(self, dep: Deployment) -> None:
        index = dep.current_step
        now = self.clock()
        # Keep watching the canary at its current weight while a human decides
        if index > 0 and self._evaluate_if_due(dep, index - 1, now):
            return
        approval = self.store.find_approval(dep, "promotion", index)
        if approval is None or approval.decision == "approved":
            self.store.transition(dep, Status.IN_PROGRESS)
            if approval is not None:
                self._audit("approval.consumed", dep, {"approval_id": approval.id, "by": approval.decided_by})
            return
        if approval.decision in ("rejected", "expired"):
            note = f": {approval.comment}" if approval.comment else ""
            self._begin_rollback(dep, f"promotion to '{dep.steps[index].name}' {approval.decision} by {approval.decided_by or 'timeout'}{note}")
            return
        if (now - approval.requested_at).total_seconds() > self.cfg.approval_timeout_s:
            self.store.expire_approval(approval)
            self._begin_rollback(dep, f"approval for '{dep.steps[index].name}' expired after {self.cfg.approval_timeout_s // 60} min")

    def _promote(self, dep: Deployment) -> None:
        now = self.clock()
        try:
            self.traffic.promote(dep, self._keepalive(dep))
        except TrafficError as exc:
            self._begin_rollback(dep, f"promotion failed: {exc}")
            return
        if self.store.transition(dep, Status.SUCCEEDED, finished_at=now, current_weight=100):
            self.store.release_lock(dep)
            self.store.expire_open_approvals(dep)
            OUTCOMES.labels(dep.service_name, dep.environment_name, "succeeded").inc()
            WEIGHT.labels(dep.service_name, dep.environment_name).set(0)
            self._audit("deployment.succeeded", dep, {"version": dep.version})
            self._notify(dep, "succeeded", None)

    def _begin_rollback(self, dep: Deployment, reason: str, actor: str = "deployer") -> None:
        if dep.status != Status.ROLLING_BACK:
            if not self.store.transition(dep, Status.ROLLING_BACK, rollback_reason=reason[:2000]):
                return
            self._audit("rollback.started", dep, {"reason": reason, "step": dep.steps[dep.current_step].name, "weight": dep.current_weight}, actor=actor)
            log.warning("rolling back %s %s: %s", dep.service_name, dep.version, reason)
        self._finish_rollback(dep)

    def _finish_rollback(self, dep: Deployment) -> None:
        now = self.clock()
        # Snapshot the evidence BEFORE removing the canary: afterwards its pods, their
        # OOMKilled status and their logs are gone. current_weight is still the live weight here.
        diagnostics: dict = {}
        try:
            diagnostics = self.traffic.diagnostics(dep) or {}
        except Exception:  # noqa: BLE001 - evidence is nice-to-have, rollback is not
            pass
        diagnostics["weight_at_rollback"] = dep.current_weight
        live = [i for i, s in enumerate(dep.steps[: dep.current_step + 1]) if s.weight == dep.current_weight]
        diagnostics["step_at_rollback"] = dep.steps[live[-1]].name if live else dep.steps[dep.current_step].name
        try:
            self.traffic.rollback(dep, self._keepalive(dep))
        except TrafficError as exc:
            attempts = self._rollback_attempts.get(dep.id, 0) + 1
            self._rollback_attempts[dep.id] = attempts
            log.error("rollback attempt %d failed for %s: %s", attempts, dep.id, exc)
            if attempts >= self.cfg.max_rollback_attempts:
                self.store.transition(dep, Status.FAILED, finished_at=now)
                self.store.expire_open_approvals(dep)
                self._audit("rollback.failed", dep, {"error": str(exc), "attempts": attempts})
                OUTCOMES.labels(dep.service_name, dep.environment_name, "failed").inc()
            return  # retried next tick
        self.store.set_step(dep, dep.current_step, "failed", now)
        if self.store.transition(dep, Status.ROLLED_BACK, finished_at=now, current_weight=0):
            self.store.release_lock(dep)
            expired = self.store.expire_open_approvals(dep)
            OUTCOMES.labels(dep.service_name, dep.environment_name, "rolled_back").inc()
            WEIGHT.labels(dep.service_name, dep.environment_name).set(0)
            self._audit("rollback.completed", dep, {"reason": dep.rollback_reason, "approvals_expired": expired})
            self._notify(dep, "rolled_back", diagnostics)

    # ------------------------------------------------------------------ helpers
    def _evaluate_if_due(self, dep: Deployment, index: int, now: datetime) -> bool:
        """Run every check if the interval has passed. Returns True if we rolled back."""
        if not dep.checks:
            return False
        last = self.store.last_evaluated_at(dep, index)
        if last is not None and (now - last).total_seconds() < self.cfg.eval_interval_s:
            return False

        results = [self._evaluate_check(dep, check) for check in dep.checks]
        self.store.record_results(dep, index, results, now)
        for result in results:
            EVALS.labels(dep.service_name, result.check.metric_name, result.outcome).inc()
            history = self.store.outcome_history(dep, index, result.check.id)
            if consecutive_failures(history) >= result.check.failure_limit:
                step = dep.steps[index]
                self._begin_rollback(dep, f"'{step.name}' ({step.weight}%): {result.detail}")
                return True
        return False

    def _evaluate_check(self, dep: Deployment, check) -> CheckResult:
        try:
            observed = self.metrics.query(render(check.promql, dep.service_name, dep.version, dep.namespace))
            baseline = None
            if check.compare_to_baseline and dep.baseline_version:
                baseline = self.metrics.query(render(check.promql, dep.service_name, dep.baseline_version, dep.namespace))
            return evaluate(check, observed, baseline)
        except (MetricsUnavailable, ValueError) as exc:
            return evaluate(check, None, None, error=str(exc))

    def _keepalive(self, dep: Deployment) -> Callable[[], None]:
        def keepalive() -> None:
            if not self.store.heartbeat(dep.id, self.cfg.controller_id):
                raise LostOwnership(f"lost deployment {dep.id} while waiting on Kubernetes")
            self.store.renew_lock(dep, self.cfg.controller_id, self.cfg.lease_s)

        return keepalive

    def _note_wait(self, dep: Deployment, kind: str, message: str) -> None:
        key = (dep.id, kind)
        if key not in self._waits_noted:
            self._waits_noted.add(key)
            self._audit("deployment.waiting", dep, {"on": kind, "message": message})

    def _audit(self, action: str, dep: Deployment, payload: dict, actor: str | None = None) -> None:
        self.store.audit(actor or self.cfg.controller_id, "system" if actor in (None, "deployer") else "human", action, dep.id, payload)

    def _notify(self, dep: Deployment, outcome: str, diagnostics: dict | None) -> None:
        if self.on_finished is None:
            return
        try:
            self.on_finished(dep, outcome, diagnostics)
        except Exception:  # noqa: BLE001 - notification must never break a rollout
            log.exception("on_finished hook failed")


class Controller(threading.Thread):
    """Claims deployments and drives each one in a worker thread."""

    def __init__(self, engine: RolloutEngine, poll_s: float = 5.0) -> None:
        super().__init__(daemon=True, name="rollout-controller")
        self.engine = engine
        self.poll_s = poll_s
        self.stop_event = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=engine.cfg.max_concurrent, thread_name_prefix="rollout")
        self.running: set[int] = set()
        self.lock = threading.Lock()

    def run(self) -> None:
        cfg = self.engine.cfg
        while not self.stop_event.is_set():
            try:
                with self.lock:
                    free = cfg.max_concurrent - len(self.running)
                if free > 0:
                    for dep_id in self.engine.store.claim(cfg.controller_id, cfg.stale_after_s, free):
                        with self.lock:
                            if dep_id in self.running:
                                continue
                            self.running.add(dep_id)
                        self.pool.submit(self._drive, dep_id)
            except Exception:  # noqa: BLE001
                log.exception("claim loop failed")
            self.stop_event.wait(self.poll_s)

    def _drive(self, dep_id: int) -> None:
        try:
            self.engine.drive(dep_id, self.stop_event)
        finally:
            with self.lock:
                self.running.discard(dep_id)

    def stop(self) -> None:
        self.stop_event.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
