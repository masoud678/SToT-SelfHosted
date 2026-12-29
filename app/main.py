"""FastAPI application entry point. Run with:  python run.py  (or uvicorn app.main:app)"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import local_auth, admin, admin_events, admin_ilie, admin_ilie_cx, api, auth, ig_connect, youtube_api, jobs, research, research_api
from .config import BACKEND_VERSION, ROOT, settings
from .db import init_db
from .errors import ApiError
from . import build
from .security import SECURITY_HEADERS as _BASE_SECURITY_HEADERS

# The phone fetches the finished video straight from Meta's CDN to hand it to the native share sheet ("Save Video").
# Nothing else is opened up: same-origin everywhere, plus read access to the two Meta media hosts for that one fetch.
SECURITY_HEADERS = {**_BASE_SECURITY_HEADERS, "Content-Security-Policy": _BASE_SECURITY_HEADERS["Content-Security-Policy"].replace(
    "connect-src 'self';", "connect-src 'self' https://*.cdninstagram.com https://*.fbcdn.net;")}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = ROOT / "static"
LEGAL = ROOT / "legal"


SMALL_BODY_LIMIT = 16 * 1024


class _BodyTooLarge(Exception):
    pass


def _is_body_too_large(exc: BaseException) -> bool:
    # BaseHTTPMiddleware re-raises app errors inside an ExceptionGroup.
    if isinstance(exc, _BodyTooLarge):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_body_too_large(e) for e in exc.exceptions)
    return False


class BodyLimitMiddleware:
    """Counts request-body bytes as they arrive (works for chunked uploads that have no
    Content-Length) and answers 413 once the upload limit plus form overhead is passed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # Only the job-submission route accepts large bodies; everything else is small JSON.
        if scope.get("method") == "POST" and scope.get("path") == "/api/jobs":
            limit = (settings.max_upload_mb + 1) * 1_048_576
        else:
            limit = SMALL_BODY_LIMIT
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BaseException as exc:
            if started or not _is_body_too_large(exc):
                raise
            big = limit > SMALL_BODY_LIMIT
            response = JSONResponse({"error": "file_too_large" if big else "body_too_large",
                                     "message": f"Videos must be {settings.max_upload_mb} MB or smaller."
                                     if big else "The request is too large."},
                                    status_code=413)
            await response(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.is_dev and settings.base_url.startswith("https://"):
        raise RuntimeError("APP_ENV=development with a public https BASE_URL. Set APP_ENV=production.")
    settings.resolved_secret()
    local_auth.startup_notice()
    research.check_startup()
    init_db()
    if app.state.start_worker:
        jobs.worker.start()
    yield
    jobs.worker.stop()


def create_app(start_worker: bool = True) -> FastAPI:
    app = FastAPI(title="SToT", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.start_worker = start_worker

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        if request.url.path == "/api/jobs" and request.method == "POST":
            logging.getLogger("instatranscribe.jobs").warning("job request refused: %s %s", exc.status, exc.code)   # visible in the container log
        return JSONResponse({"error": exc.code, "message": exc.message, **exc.extra}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        return JSONResponse({"error": "invalid_request", "message": "The request was not valid."}, status_code=422)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Fast path: reject an oversized declared Content-Length before reading anything.
        length = request.headers.get("content-length")
        big = request.method == "POST" and request.url.path == "/api/jobs"
        limit = (settings.max_upload_mb + 1) * 1_048_576 if big else SMALL_BODY_LIMIT
        if length and length.isdigit() and int(length) > limit:
            return JSONResponse({"error": "file_too_large" if big else "body_too_large",
                                 "message": f"Videos must be {settings.max_upload_mb} MB or smaller."
                                 if big else "The request is too large."}, status_code=413)
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith("/static/") and "cache-control" not in response.headers:
            # Assets that carry ?v=<build> never change under that URL; everything else is revalidated (ETag) on each use.
            response.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if "v" in request.query_params
                                                 else "no-cache")
        return response

    app.add_middleware(BodyLimitMiddleware)  # outermost: wraps every body read
    app.include_router(auth.router)
    app.include_router(api.router)
    app.include_router(ig_connect.router)
    app.include_router(youtube_api.router)
    app.include_router(research_api.router)
    app.include_router(admin.router)
    app.include_router(admin_events.router)
    app.include_router(admin_ilie.router)
    app.include_router(admin_ilie_cx.router)
    app.include_router(local_auth.router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.mount("/legal-docs", StaticFiles(directory=LEGAL), name="legal-docs")

    @app.get("/", include_in_schema=False)
    def index():
        import re

        from fastapi.responses import HTMLResponse, RedirectResponse

        if local_auth.setup_needed():
            return RedirectResponse("/setup", status_code=303, headers={"Cache-Control": "no-store"})
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = re.sub(r"(/static/[\w./-]+\?v=)[\w.-]+", lambda m: m.group(1) + build.build_id(), html)
        # The page itself is always revalidated: a stale copy of it is what keeps old scripts alive.
        return HTMLResponse(html, headers={"Cache-Control": "no-cache", "X-Build": build.build_id(),
                                           "X-Backend": BACKEND_VERSION})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon_ico():
        return FileResponse(STATIC / "icons" / "v3" / "favicon.ico", media_type="image/x-icon")

    @app.get("/apple-touch-icon.png", include_in_schema=False)
    @app.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
    def apple_touch_icon():
        return FileResponse(STATIC / "icons" / "v3" / "apple-touch-icon.png", media_type="image/png")

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        # Served from the root so its scope is the whole app. The cache name carries the build id, so every release installs a
        # new worker and the old caches are deleted on activation. Never cached by the browser.
        from fastapi.responses import Response

        js = (STATIC / "sw.js").read_text(encoding="utf-8").replace("it-static-v3", "it-static-" + build.build_id())
        return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/legal", include_in_schema=False)
    def legal():
        return FileResponse(STATIC / "legal.html")

    @app.get("/verify", include_in_schema=False)
    def verify():
        return FileResponse(STATIC / "verify.html")

    @app.get("/healthz", include_in_schema=False)
    def health():
        return JSONResponse({"ok": True, "worker_waiting": jobs.worker.waiting_reason, "backend": BACKEND_VERSION},
                            headers={"X-Backend": BACKEND_VERSION})

    return app


app = create_app()
