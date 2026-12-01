import logging
from collections.abc import Callable

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app

from .logging import configure_logging, log_extra
from .metrics import BUILD_INFO, MetricsMiddleware
from .settings import CommonSettings


def create_app(
    settings: CommonSettings,
    title: str,
    readiness_check: Callable[[], bool] | None = None,
    lifespan=None,
) -> FastAPI:
    """FastAPI app with JSON logs, /metrics, /healthz, /readyz and error logging."""
    configure_logging(settings.service_name, settings.app_version, settings.log_level)
    log = logging.getLogger(settings.service_name)
    BUILD_INFO.labels(settings.service_name, settings.app_version, settings.bad_release or "none").set(1)

    app = FastAPI(title=title, version=settings.app_version, lifespan=lifespan)
    app.add_middleware(MetricsMiddleware, service=settings.service_name, version=settings.app_version)
    app.mount("/metrics", make_asgi_app())

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        # Liveness: the process is up. Never check dependencies here, or a DB
        # outage makes Kubernetes restart every pod.
        return {"status": "ok", "version": settings.app_version}

    @app.get("/readyz", include_in_schema=False)
    def readyz():
        # Readiness: can this pod serve traffic right now?
        if readiness_check is not None and not readiness_check():
            return JSONResponse({"status": "not-ready"}, status_code=503)
        return {"status": "ready"}

    @app.exception_handler(Exception)
    async def unhandled(request, exc: Exception):
        log.exception("unhandled error", extra=log_extra(path=request.url.path))
        return JSONResponse({"error": "internal_error"}, status_code=500)

    return app
