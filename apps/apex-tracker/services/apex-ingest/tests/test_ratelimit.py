import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ratelimit import TokenBucket, backoff_delay, bad_backoff_delay  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def test_bucket_limits_rate():
    clock = FakeClock()
    bucket = TokenBucket(rate=4, clock=clock, sleep=clock.sleep)
    for _ in range(20):
        bucket.acquire()
    # 4 burst tokens, then 16 more at 4/s = 4 seconds
    assert 3.9 <= clock.t <= 4.1


def test_try_acquire_without_blocking():
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=1, clock=clock, sleep=clock.sleep)
    assert bucket.try_acquire()
    assert not bucket.try_acquire()
    clock.t += 1
    assert bucket.try_acquire()


def test_backoff_grows_and_caps():
    assert backoff_delay(0, rng=lambda: 1.0) == 0.5
    assert backoff_delay(3, rng=lambda: 1.0) == 4.0
    assert backoff_delay(20, rng=lambda: 1.0) == 30.0


def test_backoff_respects_retry_after():
    assert backoff_delay(0, retry_after=2.0, rng=lambda: 0.0) == 2.0


def test_bad_release_ignores_retry_after():
    assert bad_backoff_delay(3, retry_after=5.0) == 0.0
