import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

repository = pytest.importorskip("app.repository", reason="needs sqlalchemy (installed via make setup)")


class FakeOrig(Exception):
    pass


def operational(code):
    from sqlalchemy.exc import OperationalError

    return OperationalError("stmt", {}, FakeOrig(code, "msg"))


def test_retries_deadlock_then_succeeds():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise operational(1213)
        return "ok"

    assert repository.retry_on_deadlock(flaky, sleep=lambda s: None) == "ok"
    assert len(calls) == 3


def test_other_errors_are_not_retried():
    calls = []

    def broken():
        calls.append(1)
        raise operational(1146)   # table doesn't exist: retrying won't help

    from sqlalchemy.exc import OperationalError

    with pytest.raises(OperationalError):
        repository.retry_on_deadlock(broken, sleep=lambda s: None)
    assert len(calls) == 1
