"""pdctl: the PatchDay command line. Standard library only.

    export PATCHDAY_URL=http://localhost:30080 PATCHDAY_TOKEN=<admin token>
    pdctl ls
    pdctl status 12 --watch
    pdctl approvals
    pdctl approve 5 -m "looks good"
    pdctl rollback 12 -r "leaderboard showing wrong ranks"
    pdctl deploy profiles prod --version 3f9c2ab --image patchday/profiles:3f9c2ab --commit 3f9c2ab
    pdctl freeze add prod "Pro tournament weekend" --from 2027-01-29T00:00 --to 2027-02-01T00:00 -r "peak traffic"
    pdctl dora prod
    pdctl service register apps/apex-tracker/services/profiles/service.yaml
    pdctl service ls
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp-server"))
from patchday_mcp.client import DeployerClient, DeployerError  # noqa: E402

ICONS = {"queued": "⏳", "in_progress": "🚀", "paused": "⏸ ", "awaiting_approval": "✋", "succeeded": "✅",
         "rolling_back": "↩️ ", "rolled_back": "🛑", "failed": "💥", "cancelled": "✖ "}
TERMINAL = {"succeeded", "rolled_back", "failed", "cancelled"}


def table(rows: list[dict], cols: list[str]) -> str:
    if not rows:
        return "(none)"
    widths = {c: max(len(c), *(len(str(r.get(c) if r.get(c) is not None else "")) for r in rows)) for c in cols}
    lines = ["  ".join(c.upper().ljust(widths[c]) for c in cols)]
    for r in rows:
        lines.append("  ".join(str(r.get(c) if r.get(c) is not None else "").ljust(widths[c]) for c in cols))
    return "\n".join(lines)


def show_status(api: DeployerClient, dep_id: int) -> str:
    d = api.get(f"/deployments/{dep_id}")
    dep = d["deployment"]
    out = [f"{ICONS.get(dep['status'], '')} #{dep['id']} {dep['service']} {dep['version']} -> {dep['environment']}: {dep['status']} "
           f"({dep['current_weight']}% on new version)"]
    for s in d["steps"]:
        marker = "▶" if s["step_index"] == dep["current_step"] and dep["status"] not in TERMINAL else " "
        out.append(f"  {marker} {s['step_name']:<10} {s['target_weight']:>3}%  hold {s['hold_seconds']:>4}s  {s['status']}")
    if dep.get("rollback_reason"):
        out.append(f"  reason: {dep['rollback_reason']}")
    for a in d["approvals"]:
        if a["decision"] == "pending":
            out.append(f"  ✋ waiting for approval #{a['id']} ({a['approval_type']}): pdctl approve {a['id']}")
    if d["recent_results"]:
        out.append("  latest checks:")
        seen = set()
        for r in d["recent_results"]:
            if r["metric_name"] in seen:
                continue
            seen.add(r["metric_name"])
            out.append(f"    {r['outcome']:<12} {r['detail']}")
    if d.get("timeline"):
        out.append("  timeline (latest):")
        for t in d["timeline"][-4:]:
            payload = t["payload"] if isinstance(t["payload"], dict) else json.loads(t["payload"] or "{}")
            note = payload.get("message") or payload.get("reason") or payload.get("step") or ""
            out.append(f"    {str(t['occurred_at'])[:19]}  {t['action']:<22} {note}")
    if d.get("explanation"):
        out.append("\n" + d["explanation"]["summary"])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pdctl", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=os.environ.get("PATCHDAY_URL", "http://localhost:30080"))
    p.add_argument("--token", default=os.environ.get("PATCHDAY_TOKEN", ""))
    p.add_argument("--json", action="store_true", help="raw JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)

    ls = sub.add_parser("ls", help="list deployments")
    ls.add_argument("--service"); ls.add_argument("--env"); ls.add_argument("--status"); ls.add_argument("-n", type=int, default=15)

    st = sub.add_parser("status", help="show one deployment")
    st.add_argument("id", type=int); st.add_argument("--watch", "-w", action="store_true")

    dp = sub.add_parser("deploy", help="start a deployment")
    dp.add_argument("service"); dp.add_argument("environment")
    dp.add_argument("--version", required=True); dp.add_argument("--image", required=True)
    dp.add_argument("--commit", required=True); dp.add_argument("--pr", type=int)
    dp.add_argument("--hotfix", action="store_true"); dp.add_argument("--migration-report", type=Path)
    dp.add_argument("--wait", action="store_true", help="block until finished; exit 1 unless it succeeded")
    dp.add_argument("--timeout", type=int, default=3600)

    sub.add_parser("approvals", help="pending approvals")
    for name in ("approve", "reject"):
        a = sub.add_parser(name); a.add_argument("id", type=int); a.add_argument("-m", "--comment")
    rb = sub.add_parser("rollback"); rb.add_argument("id", type=int); rb.add_argument("-r", "--reason", required=True)
    for name in ("pause", "resume", "cancel"):
        sub.add_parser(name).add_argument("id", type=int)

    fz = sub.add_parser("freeze", help="manage freeze windows")
    fsub = fz.add_subparsers(dest="fcmd", required=True)
    fadd = fsub.add_parser("add"); fadd.add_argument("environment"); fadd.add_argument("name")
    fadd.add_argument("--from", dest="starts", required=True); fadd.add_argument("--to", dest="ends", required=True)
    fadd.add_argument("-r", "--reason", required=True); fadd.add_argument("--service"); fadd.add_argument("--no-hotfix", action="store_true")
    fls = fsub.add_parser("ls"); fls.add_argument("environment", nargs="?")
    frm = fsub.add_parser("rm"); frm.add_argument("id", type=int)

    dora = sub.add_parser("dora"); dora.add_argument("environment", nargs="?", default="prod"); dora.add_argument("--days", type=int, default=30)

    sv = sub.add_parser("service", help="register apps' services with the platform")
    svsub = sv.add_subparsers(dest="scmd", required=True)
    svr = svsub.add_parser("register"); svr.add_argument("files", nargs="+", type=Path)
    svsub.add_parser("ls")

    args = p.parse_args(argv)
    api = DeployerClient(args.url, args.token)

    def emit(data, render=None):
        print(json.dumps(data, indent=2, default=str) if args.json or render is None else render(data))

    try:
        match args.cmd:
            case "ls":
                emit(api.get("/deployments", service=args.service, environment=args.env, status=args.status, limit=args.n),
                     lambda d: table(d["deployments"], ["id", "service", "environment", "version", "status", "current_weight", "triggered_by", "created_at"]))
            case "status":
                while True:
                    text = show_status(api, args.id)
                    if args.watch:
                        print("\033[2J\033[H" + text, flush=True)
                        if any(f": {s} " in text.splitlines()[0] for s in TERMINAL):
                            break
                        time.sleep(5)
                    else:
                        print(text)
                        break
            case "deploy":
                body = {"service": args.service, "environment": args.environment, "version": args.version,
                        "image": args.image, "commit_sha": args.commit, "pr_number": args.pr, "is_hotfix": args.hotfix,
                        "author": os.environ.get("GITHUB_ACTOR", os.environ.get("USER", "unknown"))}
                if args.migration_report and args.migration_report.exists():
                    body["migration_report"] = json.loads(args.migration_report.read_text())
                result = api.post("/deployments", body)
                emit(result, lambda d: f"queued deployment #{d['deployment_id']}: {' → '.join(d['plan'])}" + "".join(f"\n  note: {n}" for n in d["notes"]))
                if args.wait:
                    deadline = time.time() + args.timeout
                    dep_id = result["deployment_id"]
                    last = None
                    while time.time() < deadline:
                        dep = api.get(f"/deployments/{dep_id}")["deployment"]
                        line = f"{dep['status']} {dep['current_weight']}%"
                        if line != last:
                            print(f"  {ICONS.get(dep['status'], '')} {line}", flush=True)
                            last = line
                        if dep["status"] in TERMINAL:
                            if dep["status"] != "succeeded":
                                print(show_status(api, dep_id))
                            return 0 if dep["status"] == "succeeded" else 1
                        time.sleep(10)
                    print("timed out waiting")
                    return 1
            case "approvals":
                emit(api.get("/approvals"), lambda d: table(d["approvals"], ["id", "approval_type", "service", "environment", "version", "requested_by", "requested_at", "comment"]))
            case "approve" | "reject":
                emit(api.post(f"/approvals/{args.id}/{args.cmd}", {"comment": args.comment}), lambda d: f"approval #{d['approval_id']}: {d['decision']}")
            case "rollback":
                emit(api.post(f"/deployments/{args.id}/rollback", {"reason": args.reason}), lambda d: d["message"])
            case "pause" | "resume" | "cancel":
                emit(api.post(f"/deployments/{args.id}/{args.cmd}"), lambda d: f"#{d['deployment_id']} is now {d['status']}")
            case "freeze":
                if args.fcmd == "add":
                    emit(api.post("/freezes", {"environment": args.environment, "service": args.service, "name": args.name,
                                               "starts_at": args.starts, "ends_at": args.ends, "reason": args.reason,
                                               "allow_hotfix": not args.no_hotfix}), lambda d: f"freeze #{d['freeze_id']} created")
                elif args.fcmd == "ls":
                    emit(api.get("/freezes", environment=args.environment),
                         lambda d: table(d["freezes"], ["id", "environment", "service", "name", "starts_at", "ends_at", "active_now", "reason"]))
                else:
                    api.request("DELETE", f"/freezes/{args.id}")
                    print(f"freeze #{args.id} deleted")
            case "service":
                if args.scmd == "ls":
                    emit(api.get("/services"), lambda d: table(d["policies"], ["app", "name", "environment", "strategy", "checks"]))
                else:
                    import yaml  # installed in .venv (requirements-dev.txt)

                    # bin/pdctl cd's into platform/cli; resolve paths from where the user ran it
                    base = Path(os.environ.get("PDCTL_CWD", "."))
                    for path in args.files:
                        path = path if path.is_absolute() else base / path
                        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
                        if not spec.get("rollout", True):
                            print(f"skip       {spec.get('name')} (rollout: false)")
                            continue
                        res = api.post("/services", spec)
                        prod = next((p for p in res["policies"] if p["environment"] == "prod"), res["policies"][0])
                        print(f"registered {res['service']:<14} app={res['app']:<14} {prod['strategy']:<8} checks: {', '.join(prod['checks'])}")
            case "dora":
                emit(api.get("/dora", environment=args.environment, days=args.days),
                     lambda d: f"{d['environment']} last {d['days']} days: {d['deploys_per_day']} deploys/day, "
                               f"change failure rate {d['change_failure_rate']}")
    except DeployerError as exc:
        print(f"pdctl: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
