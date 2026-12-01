from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import Connection

from .settings import CommonSettings


def make_engine(settings: CommonSettings, pool_size: int = 5) -> Engine:
    return create_engine(
        settings.mysql_url(),
        pool_size=pool_size,
        max_overflow=5,
        pool_pre_ping=True,       # survive MySQL restarts
        pool_recycle=1800,        # avoid MySQL wait_timeout disconnects
        future=True,
    )


@contextmanager
def transaction(engine: Engine) -> Iterator[Connection]:
    """One transaction; commits on success, rolls back on exception."""
    with engine.begin() as conn:
        yield conn


def ping(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
