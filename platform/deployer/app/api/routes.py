"""Deployer HTTP API. Used by GitHub Actions, pdctl, the MCP server and you."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from ..domain import Freeze, parse_steps
from ..policy.rules import Principal, can_decide_approval, freeze_decision, rollback_needs_approval
from ..registry import SpecError
from ..registry_store import register_service
from .auth import TokenAuth, require

ACTIVE = "('queued','in_progress','paused','awaiting_approval','rolling_back')"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def to_utc_naive(value: datetime) -> datetime:
    """The DB stores naive UTC. Accept '2027-01-29T00:00:00-05:00' and convert properly."""
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


class MigrationFile(BaseModel):
    file: str
    backward_compatible: bool
    violations: list[dict] = []


class DeployRequest(BaseModel):
    service: str
    environment: str
    version: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    image: str = Field(max_length=255)
    image_digest: str | None = None
    commit_sha: str = Field(pattern=r"^[0-9a-f]{7,40}$")
    pr_number: int | None = None
    author: str = "unknown"
    is_hotfix: bool = False
    migration_report: list[MigrationFile] = []


class Decision(BaseModel):
    comment: str | None = Field(default=None, max_length=500)


class RollbackRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class FreezeRequest(BaseModel):
    environment: str
    service: str | None = None
    name: str = Field(max_length=96)
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(max_length=255)
    allow_hotfix: bool = True


def build_router(engine: Engine, auth: TokenAuth) -> APIRouter:
    r = APIRouter()
    read = Depends(require(auth, "read"))

    def audit(conn, principal: Principal, action: str, dep_id: int | None, payload: dict) -> None:
        conn.execute(
            text("INSERT INTO audit_events (actor, actor_type, action, deployment_id, payload) VALUES (:a, :t, :act, :d, :p)"),
            {"a": principal.actor, "t": principal.actor_type, "act": action, "d": dep_id, "p": json.dumps(payload, default=str)},
        )

    # ------------------------------------------------------------------ deployments
    @r.post("/deployments", status_code=202)
    def create_deployment(body: DeployRequest, who: Principal = Depends(require(auth, "deploy"))):
        with engine.begin() as conn:
            svc = conn.execute(text("SELECT id FROM services WHERE name = :n"), {"n": body.service}).scalar()
            env = conn.execute(text("SELECT id FROM environments WHERE name = :n"), {"n": body.environment}).scalar()
            if svc is None or env is None:
                raise HTTPException(404, f"unknown service {body.service!r} or environment {body.environment!r}")
            policy = conn.execute(
                text("SELECT steps_json FROM rollout_policies WHERE service_id = :s AND environment_id = :e"), {"s": svc, "e": env}
            ).scalar()
            if policy is None:
                raise HTTPException(422, "no rollout policy for this service/environment")
            steps = parse_steps(policy)

            # Release = immutable artifact. Same version must mean the same image.
            existing = conn.execute(
                text("SELECT id, image FROM releases WHERE service_id = :s AND version = :v"), {"s": svc, "v": body.version}
            ).first()
            if existing and existing.image != body.image:
                raise HTTPException(409, f"version {body.version} already registered with image {existing.image}")
            if existing:
                release_id = existing.id
            else:
                release_id = conn.execute(
                    text(
                        """INSERT INTO releases (service_id, version, image, image_digest, commit_sha, pr_number, author)
                           VALUES (:s, :v, :img, :dig, :sha, :pr, :author)"""
                    ),
                    {"s": svc, "v": body.version, "img": body.image, "dig": body.image_digest, "sha": body.commit_sha,
                     "pr": body.pr_number, "author": body.author},
                ).lastrowid

            # Gate 1: database migrations must be backward compatible (expand/contract)
            blocked = [m for m in body.migration_report if not m.backward_compatible]
            for m in body.migration_report:
                conn.execute(
                    text(
                        """INSERT INTO migration_checks (release_id, migration_file, is_backward_compatible, violations)
                           VALUES (:r, :f, :ok, :v)"""
                    ),
                    {"r": release_id, "f": m.file[:255], "ok": m.backward_compatible, "v": json.dumps(m.violations)},
                )
            if blocked:
                audit(conn, who, "deployment.blocked", None, {"reason": "migration", "files": [m.file for m in blocked]})
                raise HTTPException(422, {"error": "blocked by migration-checker", "files": [m.model_dump() for m in blocked]})

            # Gate 2: freeze windows (the engine re-checks before starting)
            freezes = conn.execute(
                text(
                    """SELECT id, name, reason, allow_hotfix, ends_at FROM freeze_windows
                       WHERE environment_id = :e AND (service_id IS NULL OR service_id = :s)
                         AND UTC_TIMESTAMP(3) BETWEEN starts_at AND ends_at"""
                ),
                {"e": env, "s": svc},
            ).all()
            decision = freeze_decision([Freeze(f.id, f.name, f.reason, bool(f.allow_hotfix)) for f in freezes], body.is_hotfix)
            if decision.blocked:
                raise HTTPException(409, {"error": decision.message, "ends_at": str(freezes[0].ends_at), "hint": "set is_hotfix=true for emergencies"})

            # Gate 3: don't run the same release twice at once
            dup = conn.execute(
                text(f"SELECT id FROM deployments WHERE release_id = :r AND environment_id = :e AND status IN {ACTIVE}"),
                {"r": release_id, "e": env},
            ).scalar()
            if dup:
                raise HTTPException(409, {"error": "this release is already being deployed", "deployment_id": dup})

            source = {"ci": "github_actions", "agent": "mcp"}.get(who.role.value, "api")
            dep_id = conn.execute(
                text(
                    """INSERT INTO deployments (release_id, environment_id, status, trigger_source, triggered_by, is_hotfix, plan_json)
                       VALUES (:r, :e, 'queued', :src, :by, :hotfix, :plan)"""
                ),
                {"r": release_id, "e": env, "src": source, "by": who.actor, "hotfix": body.is_hotfix,
                 "plan": json.dumps([s.__dict__ for s in steps])},
            ).lastrowid
            waiting = conn.execute(
                text(
                    f"""SELECT COUNT(*) FROM deployments d JOIN releases rr ON rr.id = d.release_id
                        WHERE rr.service_id = :s AND d.environment_id = :e AND d.status IN {ACTIVE} AND d.id <> :id"""
                ),
                {"s": svc, "e": env, "id": dep_id},
            ).scalar()
            audit(conn, who, "deployment.created", dep_id, {"version": body.version, "environment": body.environment, "hotfix": body.is_hotfix})

        notes = []
        if waiting:
            notes.append(f"queued behind {waiting} other deployment(s) of {body.service} in {body.environment}")
        if decision.needs_override:
            notes.append(decision.message)
        return {"deployment_id": dep_id, "release_id": release_id, "status": "queued", "notes": notes,
                "plan": [f"{s.name} {s.weight}%" for s in steps]}

    @r.get("/deployments")
    def list_deployments(
        service: str | None = None, environment: str | None = None, status: str | None = None,
        limit: int = Query(20, le=200), _: Principal = read,
    ):
        where, params = ["1=1"], {"limit": limit}
        if service:
            where.append("s.name = :service")
            params["service"] = service
        if environment:
            where.append("e.name = :env")
            params["env"] = environment
        if status:
            where.append("d.status = :status")
            params["status"] = status
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"""SELECT d.id, s.name AS service, e.name AS environment, r.version, d.status, d.current_step,
                               d.current_weight, d.triggered_by, d.is_hotfix, d.created_at, d.started_at, d.finished_at,
                               d.rollback_reason
                        FROM deployments d JOIN releases r ON r.id = d.release_id JOIN services s ON s.id = r.service_id
                        JOIN environments e ON e.id = d.environment_id
                        WHERE {' AND '.join(where)} ORDER BY d.id DESC LIMIT :limit"""
                ),
                params,
            )
            return {"deployments": [dict(x._mapping) for x in rows]}

    @r.get("/deployments/{dep_id}")
    def get_deployment(dep_id: int, _: Principal = read):
        with engine.connect() as conn:
            dep = conn.execute(
                text(
                    """SELECT d.*, r.version, r.image, r.commit_sha, r.pr_number, s.name AS service, e.name AS environment
                       FROM deployments d JOIN releases r ON r.id = d.release_id JOIN services s ON s.id = r.service_id
                       JOIN environments e ON e.id = d.environment_id WHERE d.id = :id"""
                ),
                {"id": dep_id},
            ).mappings().first()
            if dep is None:
                raise HTTPException(404, "deployment not found")
            steps = [dict(x._mapping) for x in conn.execute(
                text("SELECT step_index, step_name, target_weight, hold_seconds, status, started_at, finished_at "
                     "FROM deployment_steps WHERE deployment_id = :id ORDER BY step_index"), {"id": dep_id})]
            results = [dict(x._mapping) for x in conn.execute(
                text("""SELECT s.step_name, c.metric_name, r.outcome, r.observed_value, r.baseline_value, c.comparator,
                               c.threshold, c.min_observed, r.detail, r.evaluated_at
                        FROM analysis_results r JOIN deployment_steps s ON s.id = r.deployment_step_id
                        JOIN analysis_checks c ON c.id = r.check_id
                        WHERE s.deployment_id = :id ORDER BY r.evaluated_at DESC, r.id DESC LIMIT 60"""), {"id": dep_id})]
            approvals = [dict(x._mapping) for x in conn.execute(
                text("SELECT id, approval_type, step_index, decision, requested_by, requested_at, decided_by, decided_at, comment "
                     "FROM approvals WHERE deployment_id = :id ORDER BY id"), {"id": dep_id})]
            explanation = conn.execute(
                text("SELECT summary, model, persona, github_comment_url, created_at FROM ai_explanations "
                     "WHERE deployment_id = :id ORDER BY id DESC LIMIT 1"), {"id": dep_id}).mappings().first()
            audit_rows = [dict(x._mapping) for x in conn.execute(
                text("SELECT occurred_at, actor, actor_type, action, payload FROM audit_events "
                     "WHERE deployment_id = :id ORDER BY id"), {"id": dep_id})]
        out = dict(dep)
        out["plan_json"] = json.loads(out["plan_json"]) if isinstance(out["plan_json"], str) else out["plan_json"]
        return {"deployment": out, "steps": steps, "recent_results": results, "approvals": approvals,
                "explanation": dict(explanation) if explanation else None, "timeline": audit_rows}

    def _flip(dep_id: int, who: Principal, frm: str, to: str, action: str):
        with engine.begin() as conn:
            result = conn.execute(
                text("UPDATE deployments SET status = :to, row_version = row_version + 1 WHERE id = :id AND status = :frm"),
                {"id": dep_id, "frm": frm, "to": to},
            )
            if result.rowcount != 1:
                raise HTTPException(409, f"deployment is not {frm}")
            audit(conn, who, action, dep_id, {})
        return {"deployment_id": dep_id, "status": to}

    @r.post("/deployments/{dep_id}/pause")
    def pause(dep_id: int, who: Principal = Depends(require(auth, "pause"))):
        return _flip(dep_id, who, "in_progress", "paused", "deployment.paused")

    @r.post("/deployments/{dep_id}/resume")
    def resume(dep_id: int, who: Principal = Depends(require(auth, "pause"))):
        return _flip(dep_id, who, "paused", "in_progress", "deployment.resumed")

    @r.post("/deployments/{dep_id}/cancel")
    def cancel(dep_id: int, who: Principal = Depends(require(auth, "deploy"))):
        result = _flip(dep_id, who, "queued", "cancelled", "deployment.cancelled")
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE approvals SET decision='expired', decided_at=UTC_TIMESTAMP(3) WHERE deployment_id=:d AND decision='pending'"),
                {"d": dep_id},
            )
        return result

    @r.post("/deployments/{dep_id}/rollback", status_code=202)
    def rollback(dep_id: int, body: RollbackRequest, who: Principal = Depends(require(auth, "rollback.request"))):
        needs_human = rollback_needs_approval(who)
        with engine.begin() as conn:
            status = conn.execute(text("SELECT status FROM deployments WHERE id = :id"), {"id": dep_id}).scalar()
            if status is None:
                raise HTTPException(404, "deployment not found")
            if status not in ("in_progress", "paused", "awaiting_approval"):
                raise HTTPException(409, f"cannot roll back a deployment that is {status}")
            approval_id = conn.execute(
                text(
                    """INSERT INTO approvals (deployment_id, approval_type, requested_by, decision, decided_by, decided_at, channel, comment)
                       VALUES (:d, 'rollback', :by, :decision, :decider, :at, :channel, :comment)"""
                ),
                {
                    "d": dep_id, "by": who.actor, "decision": "pending" if needs_human else "approved",
                    "decider": None if needs_human else who.actor, "at": None if needs_human else utcnow(),
                    "channel": "mcp" if who.actor_type == "ai_agent" else "api", "comment": body.reason,
                },
            ).lastrowid
            audit(conn, who, "rollback.requested", dep_id, {"reason": body.reason, "approval_id": approval_id, "needs_human": needs_human})
        if needs_human:
            return {"approval_id": approval_id, "status": "pending",
                    "message": f"Rollback requested. A human must run: pdctl approve {approval_id}"}
        return {"approval_id": approval_id, "status": "approved", "message": "rollback will start within a few seconds"}

    # ------------------------------------------------------------------ approvals
    @r.get("/approvals")
    def approvals(decision: str = "pending", _: Principal = read):
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    """SELECT a.id, a.deployment_id, a.approval_type, a.step_index, a.decision, a.requested_by,
                              a.requested_at, a.comment, s.name AS service, e.name AS environment, r.version
                       FROM approvals a JOIN deployments d ON d.id = a.deployment_id JOIN releases r ON r.id = d.release_id
                       JOIN services s ON s.id = r.service_id JOIN environments e ON e.id = d.environment_id
                       WHERE a.decision = :decision ORDER BY a.id DESC LIMIT 50"""
                ),
                {"decision": decision},
            )
            return {"approvals": [dict(x._mapping) for x in rows]}

    def _decide(approval_id: int, decision: str, body: Decision, who: Principal):
        ok, why = can_decide_approval(who)
        if not ok:
            raise HTTPException(403, why)
        with engine.begin() as conn:
            result = conn.execute(
                text(
                    """UPDATE approvals SET decision = :decision, decided_by = :by, decided_at = UTC_TIMESTAMP(3),
                              comment = COALESCE(:comment, comment)
                       WHERE id = :id AND decision = 'pending'"""
                ),
                {"decision": decision, "by": who.actor, "comment": body.comment, "id": approval_id},
            )
            if result.rowcount != 1:
                raise HTTPException(409, "approval not found or already decided")
            dep_id = conn.execute(text("SELECT deployment_id FROM approvals WHERE id = :id"), {"id": approval_id}).scalar()
            audit(conn, who, f"approval.{decision}", dep_id, {"approval_id": approval_id, "comment": body.comment})
        return {"approval_id": approval_id, "decision": decision}

    @r.post("/approvals/{approval_id}/approve")
    def approve(approval_id: int, body: Decision = Decision(), who: Principal = Depends(require(auth, "approve"))):
        return _decide(approval_id, "approved", body, who)

    @r.post("/approvals/{approval_id}/reject")
    def reject(approval_id: int, body: Decision = Decision(), who: Principal = Depends(require(auth, "approve"))):
        return _decide(approval_id, "rejected", body, who)

    # ------------------------------------------------------------------ freezes
    @r.get("/freezes")
    def list_freezes(environment: str | None = None, include_past: bool = False, _: Principal = read):
        sql = """SELECT f.id, e.name AS environment, s.name AS service, f.name, f.starts_at, f.ends_at, f.reason,
                        f.allow_hotfix, f.created_by,
                        (UTC_TIMESTAMP(3) BETWEEN f.starts_at AND f.ends_at) AS active_now
                 FROM freeze_windows f JOIN environments e ON e.id = f.environment_id
                 LEFT JOIN services s ON s.id = f.service_id WHERE 1=1"""
        params = {}
        if environment:
            sql += " AND e.name = :env"
            params["env"] = environment
        if not include_past:
            sql += " AND f.ends_at > UTC_TIMESTAMP(3)"
        with engine.connect() as conn:
            return {"freezes": [dict(x._mapping) for x in conn.execute(text(sql + " ORDER BY f.starts_at"), params)]}

    @r.post("/freezes", status_code=201)
    def create_freeze(body: FreezeRequest, who: Principal = Depends(require(auth, "freeze.manage"))):
        if body.ends_at <= body.starts_at:
            raise HTTPException(422, "ends_at must be after starts_at")
        with engine.begin() as conn:
            env = conn.execute(text("SELECT id FROM environments WHERE name = :n"), {"n": body.environment}).scalar()
            svc = conn.execute(text("SELECT id FROM services WHERE name = :n"), {"n": body.service}).scalar() if body.service else None
            if env is None or (body.service and svc is None):
                raise HTTPException(404, "unknown environment or service")
            fid = conn.execute(
                text(
                    """INSERT INTO freeze_windows (environment_id, service_id, name, starts_at, ends_at, reason, allow_hotfix, created_by)
                       VALUES (:e, :s, :n, :st, :en, :r, :h, :by)"""
                ),
                {"e": env, "s": svc, "n": body.name, "st": to_utc_naive(body.starts_at), "en": to_utc_naive(body.ends_at),
                 "r": body.reason, "h": body.allow_hotfix, "by": who.actor},
            ).lastrowid
            audit(conn, who, "freeze.created", None, {"freeze_id": fid, "name": body.name})
        return {"freeze_id": fid}

    @r.delete("/freezes/{freeze_id}", status_code=204)
    def delete_freeze(freeze_id: int, who: Principal = Depends(require(auth, "freeze.manage"))):
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM freeze_windows WHERE id = :id"), {"id": freeze_id})
            audit(conn, who, "freeze.deleted", None, {"freeze_id": freeze_id})

    # ------------------------------------------------------------------ insights
    @r.get("/dora")
    def dora(environment: Literal["staging", "prod"] = "prod", days: int = Query(30, ge=1, le=365), _: Principal = read):
        since = (utcnow() - timedelta(days=days)).date()
        with engine.connect() as conn:
            daily = [dict(x._mapping) for x in conn.execute(
                text("""SELECT v.* FROM v_dora_daily v JOIN environments e ON e.id = v.environment_id
                        WHERE e.name = :env AND v.day >= :since ORDER BY v.day"""), {"env": environment, "since": since})]
        ok = sum(int(d["deployments_succeeded"] or 0) for d in daily)
        bad = sum(int(d["deployments_failed"] or 0) for d in daily)
        return {
            "environment": environment, "days": days,
            "deploys_per_day": round((ok + bad) / days, 2),
            "change_failure_rate": round(bad / (ok + bad), 3) if ok + bad else None,
            "daily": daily,
        }

    # ------------------------------------------------------------------ service registry
    @r.post("/services", status_code=201)
    def register(spec: dict, who: Principal = Depends(require(auth, "service.manage"))):
        """Register (or update) a service from its service.yaml. Idempotent."""
        try:
            with engine.begin() as conn:
                summary = register_service(conn, spec)
                audit(conn, who, "service.registered", None, summary)
        except SpecError as exc:
            raise HTTPException(422, str(exc)) from None
        return summary

    @r.get("/services")
    def services(_: Principal = read):
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    """SELECT s.name, s.owner_team AS app, e.name AS environment, p.strategy, p.steps_json,
                              GROUP_CONCAT(c.metric_name ORDER BY c.id) AS checks
                       FROM rollout_policies p JOIN services s ON s.id = p.service_id
                       JOIN environments e ON e.id = p.environment_id
                       LEFT JOIN analysis_checks c ON c.policy_id = p.id AND c.enabled
                       GROUP BY s.name, s.owner_team, e.name, p.strategy, p.steps_json
                       ORDER BY s.owner_team, s.name, e.name"""
                )
            )
            return {"policies": [dict(x._mapping) for x in rows]}

    return r
