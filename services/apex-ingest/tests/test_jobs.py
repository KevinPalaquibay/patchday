import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

jobs = pytest.importorskip("app.jobs", reason="needs prometheus_client/httpx (installed via make setup)")


def test_iso_week_bounds():
    label, start, end = jobs.iso_week_bounds(datetime(2026, 11, 28, 15, 30))  # a Saturday
    assert label == "2026-W48"
    assert start == datetime(2026, 11, 23)  # Monday
    assert end == datetime(2026, 11, 30)
