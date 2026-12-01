"""Write a registered service into the platform DB (used by POST /services and tests)."""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.engine import Connection

from .registry import expand


def register_service(conn: Connection, spec: dict) -> dict:
    envs = [r.name for r in conn.execute(text("SELECT name FROM environments ORDER BY id"))]
    service, policies = expand(spec, envs)

    conn.execute(
        text(
            """INSERT INTO services (name, repo, helm_chart, owner_team) VALUES (:name, :repo, :chart, :app)
               ON DUPLICATE KEY UPDATE repo = VALUES(repo), helm_chart = VALUES(helm_chart), owner_team = VALUES(owner_team)"""
        ),
        {"name": service["name"], "repo": service["repo"], "chart": service["helm_chart"], "app": service["app"]},
    )
    service_id = conn.execute(text("SELECT id FROM services WHERE name = :n"), {"n": service["name"]}).scalar_one()

    summary = {"service": service["name"], "app": service["app"], "policies": []}
    for policy in policies:
        env_id = conn.execute(text("SELECT id FROM environments WHERE name = :n"), {"n": policy.environment}).scalar_one()
        conn.execute(
            text(
                """INSERT INTO rollout_policies (service_id, environment_id, strategy, steps_json)
                   VALUES (:s, :e, :strategy, :steps)
                   ON DUPLICATE KEY UPDATE strategy = VALUES(strategy), steps_json = VALUES(steps_json)"""
            ),
            {"s": service_id, "e": env_id, "strategy": policy.strategy, "steps": json.dumps(policy.steps)},
        )
        policy_id = conn.execute(
            text("SELECT id FROM rollout_policies WHERE service_id = :s AND environment_id = :e"), {"s": service_id, "e": env_id}
        ).scalar_one()
        # Checks are upserted by metric name, never deleted: old analysis_results still point at them.
        conn.execute(text("UPDATE analysis_checks SET enabled = FALSE WHERE policy_id = :p"), {"p": policy_id})
        for c in policy.checks:
            conn.execute(
                text(
                    """INSERT INTO analysis_checks
                         (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit, min_observed, enabled)
                       VALUES (:p, :m, :q, :cmp, :t, :base, :limit, :floor, TRUE)
                       ON DUPLICATE KEY UPDATE promql = VALUES(promql), comparator = VALUES(comparator),
                         threshold = VALUES(threshold), compare_to_baseline = VALUES(compare_to_baseline),
                         failure_limit = VALUES(failure_limit), min_observed = VALUES(min_observed), enabled = TRUE"""
                ),
                {"p": policy_id, "m": c["metric"], "q": c["promql"], "cmp": c["comparator"], "t": c["threshold"],
                 "base": c["compare_to_baseline"], "limit": c["failure_limit"], "floor": c["min_observed"]},
            )
        summary["policies"].append({
            "environment": policy.environment, "strategy": policy.strategy,
            "steps": [f"{s['name']} {s['weight']}%" for s in policy.steps],
            "checks": [c["metric"] for c in policy.checks],
        })
    return summary
