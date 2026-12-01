"""Store implementation on MySQL (patchday_platform)."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import Engine, text

from ..analysis.evaluator import CheckResult, Outcome
from ..domain import TERMINAL, Approval, Check, Deployment, Freeze, Status, StepState, check_transition, parse_steps

ACTIVE = tuple(s.value for s in Status if s not in TERMINAL)

UPDATABLE = {
    "current_step", "current_weight", "started_at", "finished_at", "rollback_reason",
    "previous_image", "baseline_version", "previous_release_id",
}

LOAD_SQL = text(
    """SELECT d.id, d.release_id, d.environment_id, d.status, d.current_step, d.current_weight, d.is_hotfix,
              d.row_version, d.controller_id, d.previous_image, d.baseline_version, d.rollback_reason,
              d.triggered_by, d.started_at, d.plan_json,
              r.version, r.image, r.pr_number, r.commit_sha, r.service_id,
              s.name AS service_name, e.name AS environment_name, e.kube_namespace, e.requires_approval,
              p.id AS policy_id, p.strategy
       FROM deployments d
       JOIN releases r          ON r.id = d.release_id
       JOIN services s          ON s.id = r.service_id
       JOIN environments e      ON e.id = d.environment_id
       JOIN rollout_policies p  ON p.service_id = r.service_id AND p.environment_id = d.environment_id
       WHERE d.id = :id"""
)


class MySQLStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # -- ownership ------------------------------------------------------------
    def claim(self, controller_id: str, stale_after_s: int, limit: int) -> list[int]:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    f"""UPDATE deployments
                        SET controller_id = :me, heartbeat_at = UTC_TIMESTAMP(3)
                        WHERE status IN {ACTIVE}
                          AND (controller_id IS NULL OR controller_id = :me
                               OR heartbeat_at IS NULL
                               OR heartbeat_at < UTC_TIMESTAMP(3) - INTERVAL :stale SECOND)
                        ORDER BY id
                        LIMIT :limit"""
                ),
                {"me": controller_id, "stale": stale_after_s, "limit": limit},
            )
            rows = conn.execute(
                text(f"SELECT id FROM deployments WHERE controller_id = :me AND status IN {ACTIVE} ORDER BY id LIMIT :limit"),
                {"me": controller_id, "limit": limit},
            )
            return [r.id for r in rows]

    def heartbeat(self, deployment_id: int, controller_id: str) -> bool:
        with self.engine.begin() as conn:
            result = conn.execute(
                text("UPDATE deployments SET heartbeat_at = UTC_TIMESTAMP(3) WHERE id = :id AND controller_id = :me"),
                {"id": deployment_id, "me": controller_id},
            )
            return result.rowcount == 1

    def load(self, deployment_id: int) -> Deployment:
        with self.engine.connect() as conn:
            row = conn.execute(LOAD_SQL, {"id": deployment_id}).mappings().first()
            if row is None:
                raise KeyError(f"deployment {deployment_id} not found")
            checks = [
                Check(c.id, c.metric_name, c.promql, c.comparator, float(c.threshold), bool(c.compare_to_baseline), c.failure_limit,
                      float(c.min_observed) if getattr(c, "min_observed", None) is not None else None)
                for c in conn.execute(text("SELECT * FROM analysis_checks WHERE policy_id = :p AND enabled ORDER BY id"), {"p": row["policy_id"]})
            ]
        return Deployment(
            id=row["id"], release_id=row["release_id"], service_id=row["service_id"], service_name=row["service_name"],
            environment_id=row["environment_id"], environment_name=row["environment_name"], namespace=row["kube_namespace"],
            requires_approval=bool(row["requires_approval"]), version=row["version"], image=row["image"],
            strategy=row["strategy"], status=Status(row["status"]), current_step=row["current_step"],
            current_weight=row["current_weight"], is_hotfix=bool(row["is_hotfix"]), row_version=row["row_version"],
            steps=parse_steps(row["plan_json"]), checks=checks, controller_id=row["controller_id"],
            previous_image=row["previous_image"], baseline_version=row["baseline_version"],
            rollback_reason=row["rollback_reason"], pr_number=row["pr_number"], commit_sha=row["commit_sha"],
            triggered_by=row["triggered_by"], started_at=row["started_at"],
        )

    def transition(self, dep: Deployment, to: Status, **fields) -> bool:
        check_transition(dep.status, to)
        unknown = set(fields) - UPDATABLE
        if unknown:
            raise ValueError(f"cannot update {unknown}")
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        sql = f"UPDATE deployments SET status = :to, row_version = row_version + 1{', ' + sets if sets else ''} WHERE id = :id AND row_version = :rv"
        with self.engine.begin() as conn:
            result = conn.execute(text(sql), {"to": to.value, "id": dep.id, "rv": dep.row_version, **fields})
        if result.rowcount != 1:
            return False
        dep.status = to
        dep.row_version += 1
        for key, value in fields.items():
            if hasattr(dep, key):
                setattr(dep, key, value)
        return True

    # -- locks ------------------------------------------------------------------
    def acquire_lock(self, dep: Deployment, holder: str, lease_s: int) -> bool:
        params = {"svc": dep.service_id, "env": dep.environment_id, "dep": dep.id, "holder": holder, "lease": lease_s}
        with self.engine.begin() as conn:
            # Take the lock if it's free, expired, or already ours. Never steal a live one.
            # expires_at is assigned LAST so the IF()s above see its old value.
            conn.execute(
                text(
                    """INSERT INTO deploy_locks (service_id, environment_id, deployment_id, holder, acquired_at, expires_at)
                       VALUES (:svc, :env, :dep, :holder, UTC_TIMESTAMP(3), UTC_TIMESTAMP(3) + INTERVAL :lease SECOND) AS new
                       ON DUPLICATE KEY UPDATE
                         deployment_id = IF(deploy_locks.expires_at < UTC_TIMESTAMP(3) OR deploy_locks.deployment_id = new.deployment_id,
                                            new.deployment_id, deploy_locks.deployment_id),
                         holder        = IF(deploy_locks.deployment_id = new.deployment_id, new.holder, deploy_locks.holder),
                         acquired_at   = IF(deploy_locks.deployment_id = new.deployment_id, new.acquired_at, deploy_locks.acquired_at),
                         expires_at    = IF(deploy_locks.deployment_id = new.deployment_id, new.expires_at, deploy_locks.expires_at)"""
                ),
                params,
            )
            owner = conn.execute(
                text("SELECT deployment_id FROM deploy_locks WHERE service_id = :svc AND environment_id = :env"), params
            ).scalar()
        return owner == dep.id

    def renew_lock(self, dep: Deployment, holder: str, lease_s: int) -> bool:
        with self.engine.begin() as conn:
            result = conn.execute(
                text(
                    """UPDATE deploy_locks SET holder = :holder, expires_at = UTC_TIMESTAMP(3) + INTERVAL :lease SECOND
                       WHERE service_id = :svc AND environment_id = :env AND deployment_id = :dep"""
                ),
                {"svc": dep.service_id, "env": dep.environment_id, "dep": dep.id, "holder": holder, "lease": lease_s},
            )
            return result.rowcount == 1

    def release_lock(self, dep: Deployment) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("DELETE FROM deploy_locks WHERE service_id = :svc AND environment_id = :env AND deployment_id = :dep"),
                {"svc": dep.service_id, "env": dep.environment_id, "dep": dep.id},
            )

    # -- policy -----------------------------------------------------------------
    def active_freezes(self, dep: Deployment, now: datetime) -> list[Freeze]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    """SELECT id, name, reason, allow_hotfix FROM freeze_windows
                       WHERE environment_id = :env AND (service_id IS NULL OR service_id = :svc)
                         AND :now BETWEEN starts_at AND ends_at"""
                ),
                {"env": dep.environment_id, "svc": dep.service_id, "now": now},
            )
            return [Freeze(r.id, r.name, r.reason, bool(r.allow_hotfix)) for r in rows]

    def _approval(self, row) -> Approval:
        return Approval(
            row.id, row.deployment_id, row.approval_type, row.step_index, row.decision,
            row.requested_by, row.requested_at, row.decided_by, row.comment,
        )

    def find_approval(self, dep: Deployment, approval_type: str, step_index: int | None) -> Approval | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    """SELECT * FROM approvals WHERE deployment_id = :dep AND approval_type = :type
                         AND step_index <=> :step ORDER BY id DESC LIMIT 1"""
                ),
                {"dep": dep.id, "type": approval_type, "step": step_index},
            ).first()
        return self._approval(row) if row else None

    def create_approval(self, dep: Deployment, approval_type: str, step_index: int | None, requested_by: str) -> Approval:
        with self.engine.begin() as conn:
            new_id = conn.execute(
                text(
                    """INSERT INTO approvals (deployment_id, approval_type, step_index, requested_by, channel)
                       VALUES (:dep, :type, :step, :by, 'api')"""
                ),
                {"dep": dep.id, "type": approval_type, "step": step_index, "by": requested_by},
            ).lastrowid
            row = conn.execute(text("SELECT * FROM approvals WHERE id = :id"), {"id": new_id}).first()
        return self._approval(row)

    def expire_approval(self, approval: Approval) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE approvals SET decision = 'expired', decided_at = UTC_TIMESTAMP(3) WHERE id = :id AND decision = 'pending'"),
                {"id": approval.id},
            )

    def expire_open_approvals(self, dep: Deployment) -> int:
        with self.engine.begin() as conn:
            result = conn.execute(
                text("UPDATE approvals SET decision = 'expired', decided_at = UTC_TIMESTAMP(3) WHERE deployment_id = :d AND decision = 'pending'"),
                {"d": dep.id},
            )
            return result.rowcount

    def approved_rollback_request(self, dep: Deployment) -> Approval | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    """SELECT * FROM approvals WHERE deployment_id = :dep AND approval_type = 'rollback'
                         AND decision = 'approved' ORDER BY id LIMIT 1"""
                ),
                {"dep": dep.id},
            ).first()
        return self._approval(row) if row else None

    # -- steps & analysis -----------------------------------------------------------
    def ensure_steps(self, dep: Deployment) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT IGNORE INTO deployment_steps (deployment_id, step_index, step_name, target_weight, hold_seconds)
                       VALUES (:dep, :i, :name, :w, :hold)"""
                ),
                [{"dep": dep.id, "i": i, "name": s.name, "w": s.weight, "hold": s.hold_s} for i, s in enumerate(dep.steps)],
            )

    def _step_id(self, conn, dep: Deployment, index: int) -> int:
        return conn.execute(
            text("SELECT id FROM deployment_steps WHERE deployment_id = :dep AND step_index = :i"), {"dep": dep.id, "i": index}
        ).scalar_one()

    def step_state(self, dep: Deployment, index: int) -> StepState:
        with self.engine.connect() as conn:
            row = conn.execute(
                text("SELECT status, started_at, finished_at FROM deployment_steps WHERE deployment_id = :dep AND step_index = :i"),
                {"dep": dep.id, "i": index},
            ).one()
        return StepState(index, row.status, row.started_at, row.finished_at)

    def set_step(self, dep: Deployment, index: int, status: str, now: datetime) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """UPDATE deployment_steps
                       SET status = :status,
                           started_at  = IF(:status = 'running' AND started_at IS NULL, :now, started_at),
                           finished_at = IF(:status IN ('passed','failed','skipped'), :now, finished_at)
                       WHERE deployment_id = :dep AND step_index = :i"""
                ),
                {"status": status, "now": now, "dep": dep.id, "i": index},
            )

    def record_results(self, dep: Deployment, index: int, results: list[CheckResult], now: datetime) -> None:
        with self.engine.begin() as conn:
            step_id = self._step_id(conn, dep, index)
            conn.execute(
                text(
                    """INSERT INTO analysis_results
                       (deployment_step_id, check_id, observed_value, baseline_value, outcome, detail, error_message, evaluated_at)
                       VALUES (:step, :check, :obs, :base, :outcome, :detail, :err, :now)"""
                ),
                [
                    {
                        "step": step_id, "check": r.check.id, "obs": r.observed, "base": r.baseline,
                        "outcome": r.outcome.value, "detail": r.detail[:500],
                        "err": r.detail if r.outcome == Outcome.INCONCLUSIVE else None, "now": now,
                    }
                    for r in results
                ],
            )

    def outcome_history(self, dep: Deployment, index: int, check_id: int) -> list[Outcome]:
        with self.engine.connect() as conn:
            step_id = self._step_id(conn, dep, index)
            rows = conn.execute(
                text(
                    """SELECT outcome FROM analysis_results WHERE deployment_step_id = :s AND check_id = :c
                       ORDER BY evaluated_at DESC, id DESC LIMIT 20"""
                ),
                {"s": step_id, "c": check_id},
            )
            return [Outcome(r.outcome) for r in rows][::-1]

    def last_evaluated_at(self, dep: Deployment, index: int) -> datetime | None:
        with self.engine.connect() as conn:
            step_id = self._step_id(conn, dep, index)
            return conn.execute(
                text("SELECT MAX(evaluated_at) FROM analysis_results WHERE deployment_step_id = :s"), {"s": step_id}
            ).scalar()

    # -- history ---------------------------------------------------------------------
    def previous_succeeded_release(self, dep: Deployment) -> int | None:
        with self.engine.connect() as conn:
            return conn.execute(
                text(
                    """SELECT d.release_id FROM deployments d JOIN releases r ON r.id = d.release_id
                       WHERE r.service_id = :svc AND d.environment_id = :env AND d.status = 'succeeded' AND d.id <> :id
                       ORDER BY d.finished_at DESC LIMIT 1"""
                ),
                {"svc": dep.service_id, "env": dep.environment_id, "id": dep.id},
            ).scalar()

    def audit(self, actor: str, actor_type: str, action: str, deployment_id: int | None, payload: dict | None = None) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT INTO audit_events (actor, actor_type, action, deployment_id, payload)
                       VALUES (:actor, :type, :action, :dep, :payload)"""
                ),
                {"actor": actor[:64], "type": actor_type, "action": action, "dep": deployment_id, "payload": json.dumps(payload or {}, default=str)},
            )
