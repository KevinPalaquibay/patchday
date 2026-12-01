"""prometheus_client if installed, otherwise no-op metrics (keeps unit tests dependency-free)."""

try:
    from prometheus_client import Counter, Gauge, Histogram
except ImportError:  # pragma: no cover - only in bare test environments

    class _Noop:
        def __init__(self, *args, **kwargs):
            pass

        def labels(self, *args, **kwargs):
            return self

        def inc(self, *args, **kwargs):
            pass

        def set(self, *args, **kwargs):
            pass

        def observe(self, *args, **kwargs):
            pass

    Counter = Gauge = Histogram = _Noop  # type: ignore[misc,assignment]

__all__ = ["Counter", "Gauge", "Histogram"]
