"""After a rollout finishes: explain rollbacks with the LLM, save it, comment on the PR."""

from __future__ import annotations

import logging
import threading

from sqlalchemy import Engine, text

from explainer import Evidence, explain

from .config import DeployerSettings
from .domain import Deployment
from .integrations.github import GitHub

log = logging.getLogger("deployer.notifier")


def build_evidence(engine: Engine, dep: Deployment, logs: str | None) -> Evidence:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """SELECT s.step_name, c.metric_name, c.comparator, c.threshold,
                          r.observed_value, r.baseline_value, r.outcome, r.evaluated_at
                   FROM deployment_steps s
                   JOIN analysis_results r ON r.deployment_step_id = s.id
                   JOIN analysis_checks  c ON c.id = r.check_id
                   WHERE s.deployment_id = :id ORDER BY r.evaluated_at, r.id"""
            ),
            {"id": dep.id},
        )
        checks = [
            {
                "step": r.step_name, "metric": r.metric_name, "outcome": r.outcome,
                "observed": float(r.observed_value) if r.observed_value is not None else None,
                "baseline": float(r.baseline_value) if r.baseline_value is not None else None,
                "threshold": float(r.threshold), "comparator": r.comparator, "at": r.evaluated_at,
            }
            for r in rows
        ]
    step = dep.steps[min(dep.current_step, len(dep.steps) - 1)]
    return Evidence(
        service=dep.service_name, environment=dep.environment_name, version=dep.version,
        baseline_version=dep.baseline_version, reason=dep.rollback_reason or "unknown", step_name=step.name,
        weight=step.weight, checks=checks, logs=logs, pr_number=dep.pr_number, commit_sha=dep.commit_sha,
        triggered_by=dep.triggered_by,
    )


class Notifier:
    def __init__(self, settings: DeployerSettings, engine: Engine) -> None:
        self.s = settings
        self.engine = engine
        self.github = GitHub(settings.github_token, settings.github_repo)

    def __call__(self, dep: Deployment, outcome: str, logs: str | None) -> None:
        threading.Thread(target=self._work, args=(dep, outcome, logs), daemon=True, name=f"notify-{dep.id}").start()

    def _work(self, dep: Deployment, outcome: str, logs: str | None) -> None:
        try:
            pr = dep.pr_number or self.github.pr_for_commit(dep.commit_sha or "")
            link = f"{self.s.public_url}/deployments/{dep.id}"
            if outcome == "rolled_back":
                ev = build_evidence(self.engine, dep, logs)
                result = explain(ev, self.s.anthropic_api_key or None, self.s.anthropic_model, self.s.explainer_persona)
                body = f"{result.summary}\n\n<sub>🎮 PatchDay deployment #{dep.id} · [details]({link}) · explanation by {result.model}</sub>"
                url = self.github.comment(pr, body) if pr else None
                with self.engine.begin() as conn:
                    conn.execute(
                        text(
                            """INSERT INTO ai_explanations (deployment_id, model, input_tokens, output_tokens, summary,
                                                            persona, posted_to_pr, github_comment_url)
                               VALUES (:dep, :model, :inp, :out, :summary, :persona, :posted, :url)"""
                        ),
                        {
                            "dep": dep.id, "model": result.model, "inp": result.input_tokens, "out": result.output_tokens,
                            "summary": result.summary, "persona": result.persona if result.persona in ("professional", "caster") else "professional",
                            "posted": url is not None, "url": url,
                        },
                    )
            elif outcome == "succeeded" and pr:
                self.github.comment(
                    pr,
                    f"✅ **{dep.service_name} `{dep.version}` is live in {dep.environment_name}.** "
                    f"Passed every step: {' → '.join(f'{s.name} ({s.weight}%)' for s in dep.steps)}. [details]({link})",
                )
        except Exception:  # noqa: BLE001
            log.exception("notification failed for deployment %s", dep.id)
