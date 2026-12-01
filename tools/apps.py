#!/usr/bin/env python3
"""Read the apps' service.yaml files so shell scripts don't have to parse YAML.

    python tools/apps.py list                 # one line per service: name<TAB>app<TAB>kind<TAB>rollout<TAB>build_dir
    python tools/apps.py get profiles helm_values
    python tools/apps.py file profiles        # path to its service.yaml
    python tools/apps.py dbs                  # app database base names, e.g. apex_tracker
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_all() -> list[tuple[Path, dict]]:
    import yaml

    out = []
    for path in sorted(ROOT.glob("apps/*/services/*/service.yaml")):
        spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        spec.setdefault("rollout", True)
        spec["_build_dir"] = str(path.parent.relative_to(ROOT))
        spec["_app_dir"] = str(path.parent.parent.parent.relative_to(ROOT))
        out.append((path, spec))
    return out


def find(name: str) -> tuple[Path, dict]:
    for path, spec in load_all():
        if spec.get("name") == name:
            return path, spec
    raise SystemExit(f"no service named {name!r} under apps/*/services/")


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd = argv[0]
    if cmd == "list":
        for _, s in load_all():
            print(f"{s['name']}\t{s.get('app', '')}\t{s.get('kind', '')}\t{'yes' if s['rollout'] else 'no'}\t{s['_build_dir']}")
    elif cmd == "get":
        _, spec = find(argv[1])
        key = {"build_dir": "_build_dir", "app_dir": "_app_dir"}.get(argv[2], argv[2])
        value = spec.get(key, "")
        print("" if value is None else value)
    elif cmd == "file":
        path, _ = find(argv[1])
        print(path.relative_to(ROOT))
    elif cmd == "dbs":
        for app_dir in sorted(ROOT.glob("apps/*/db/migrations")):
            print(app_dir.parent.parent.name.replace("-", "_"))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
