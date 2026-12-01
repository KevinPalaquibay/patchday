"""Regression: the checker must find new migrations when run from its own folder (as ship.sh and CI do)."""
import os
import subprocess
from pathlib import Path

from checker.__main__ import main

GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]


def test_finds_app_migration_from_subdirectory(tmp_path, monkeypatch, capsys):
    (tmp_path / "apps/demo/db/migrations").mkdir(parents=True)
    (tmp_path / "platform/migration-checker").mkdir(parents=True)
    (tmp_path / "platform/migration-checker/keep").write_text("x")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*GIT, "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run([*GIT, "commit", "-qm", "base"], cwd=tmp_path, check=True)
    (tmp_path / "apps/demo/db/migrations/V900__rename.sql").write_text(
        "ALTER TABLE players RENAME COLUMN player_name TO display_name;\n")
    subprocess.run([*GIT, "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run([*GIT, "commit", "-qm", "rename"], cwd=tmp_path, check=True)

    monkeypatch.chdir(tmp_path / "platform/migration-checker")
    rc = main(["--base", "HEAD~1"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL apps/demo/db/migrations/V900__rename.sql" in out
    assert "no migration changes" not in out
