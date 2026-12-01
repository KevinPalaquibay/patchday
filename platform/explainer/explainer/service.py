"""Explain a rollback in plain English.

Flow: evidence (facts from MySQL + pod logs) -> prompt -> LLM -> validate -> text.

Guardrails:
  * The LLM only ever sees facts we pass it, and is told to use only those.
  * Output is checked: it must name the failing metric and step. If it doesn't
    (or the API is down / no key configured), we fall back to a deterministic
    template. A rollback ALWAYS gets an explanation; AI just makes it nicer.
  * The persona ("caster") changes tone only. The facts block is identical.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("explainer")
PROMPTS = Path(__file__).resolve().parent / "prompts"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"


@dataclass
class Evidence:
    service: str
    environment: str
    version: str
    baseline_version: str | None
    reason: str
    step_name: str                                     # the step that was LIVE (not a step waiting for approval)
    weight: int                                        # that step's target weight, e.g. 10
    checks: list[dict] = field(default_factory=list)   # [{metric, outcome, observed, baseline, threshold, comparator, min_observed, at}]
    logs: str | None = None
    traffic_share_percent: float | None = None         # ACTUAL share (canary pods / all pods), e.g. 25.0 when 1 of 4
    pod_events: list[dict] = field(default_factory=list)   # pods that restarted / were killed, e.g. reason OOMKilled
    approvals: list[dict] = field(default_factory=list)    # who asked for what, who decided, and their comments
    pr_number: int | None = None
    commit_sha: str | None = None
    triggered_by: str | None = None

    def failing_metric(self) -> str | None:
        failed = [c for c in self.checks if c.get("outcome") == "fail"]
        return failed[-1]["metric"] if failed else None


@dataclass
class Explanation:
    summary: str
    model: str
    persona: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    used_fallback: bool = False


def load_prompt(persona: str) -> str:
    base = (PROMPTS / "rollback_v1.md").read_text(encoding="utf-8")
    style_file = PROMPTS / f"persona_{persona}.md"
    style = style_file.read_text(encoding="utf-8") if style_file.exists() else ""
    return base.replace("{{persona}}", style)


def facts_block(ev: Evidence) -> str:
    facts = {
        "service": ev.service, "environment": ev.environment,
        "new_version": ev.version, "stable_version": ev.baseline_version,
        "stopped_at_step": ev.step_name, "step_target_weight_percent": ev.weight,
        "actual_traffic_share_percent": ev.traffic_share_percent,
        "rollback_reason": ev.reason, "check_results_oldest_first": ev.checks[-30:],
        "pod_events": ev.pod_events, "approvals": ev.approvals,
    }
    logs = (ev.logs or "")[-6000:]
    return f"<facts>\n{json.dumps(facts, indent=2, default=str)}\n</facts>\n<canary_logs>\n{logs}\n</canary_logs>"


def fallback(ev: Evidence) -> str:
    metric = ev.failing_metric() or "a health check"
    share = ev.traffic_share_percent if ev.traffic_share_percent is not None else ev.weight
    lines = [
        f"**PatchDay rolled back `{ev.service}` {ev.version} in {ev.environment}.**",
        "",
        f"- Stopped at step **{ev.step_name}** with about **{share:g}%** of traffic on the new version.",
        f"- Reason: {ev.reason}",
        f"- Failing check: `{metric}`. All traffic is back on {ev.baseline_version or 'the previous version'}.",
    ]
    for pod in ev.pod_events[:3]:
        term = pod.get("last_termination") or {}
        if term.get("reason"):
            lines.append(f"- Pod `{pod['name']}` was terminated: **{term['reason']}** (exit code {term.get('exit_code')}).")
    for a in ev.approvals:
        if a.get("comment"):
            lines.append(f"- {a['type']} requested by {a['requested_by']}, {a['decision']} by {a.get('decided_by') or '-'}: \"{a['comment']}\"")
    failed = [c for c in ev.checks if c.get("outcome") == "fail"][-3:]
    if failed:
        lines += ["", "| check | observed | stable | limit |", "|---|---|---|---|"]
        for c in failed:
            lines.append(f"| {c['metric']} | {c.get('observed')} | {c.get('baseline') or '-'} | {c.get('comparator')} {c.get('threshold')} |")
    return "\n".join(lines)


def validate(text: str, ev: Evidence) -> bool:
    metric = ev.failing_metric()
    lowered = text.lower()
    if metric and metric.lower() not in lowered:
        return False
    if ev.step_name.lower() not in lowered:
        return False
    return 40 <= len(text) <= 4000


def explain(ev: Evidence, api_key: str | None, model: str, persona: str = "professional", http_post=None) -> Explanation:
    if not api_key:
        return Explanation(fallback(ev), "template", persona, used_fallback=True)
    try:
        if http_post is None:
            import httpx

            http_post = httpx.post
        resp = http_post(
            ANTHROPIC_URL,
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={
                "model": model,
                "max_tokens": 2000,
                "system": load_prompt(persona),
                "messages": [{"role": "user", "content": facts_block(ev)}],
            },
            timeout=30,
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("stop_reason") == "max_tokens":
            # Cut off mid-answer: a half-sentence on a PR is worse than the template
            usage = body.get("usage", {})
            log.warning("LLM explanation was cut off at max_tokens; using template")
            return Explanation(fallback(ev), "template", persona, usage.get("input_tokens"), usage.get("output_tokens"), True)
        text = "".join(block.get("text", "") for block in body.get("content", []) if block.get("type") == "text").strip()
        usage = body.get("usage", {})
        if not validate(text, ev):
            log.warning("LLM explanation failed validation; using template")
            return Explanation(fallback(ev), model, persona, usage.get("input_tokens"), usage.get("output_tokens"), True)
        return Explanation(text, model, persona, usage.get("input_tokens"), usage.get("output_tokens"))
    except Exception as exc:  # noqa: BLE001 - explanations are best-effort
        log.warning("LLM call failed (%s); using template", exc)
        return Explanation(fallback(ev), "template", persona, used_fallback=True)
