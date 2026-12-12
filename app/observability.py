"""Request ids, structured access logs, and security headers."""
import json
import logging
import os
import sys
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware

REQUEST_ID_HEADER = "X-Request-ID"


def _configure_logging() -> None:
    if getattr(_configure_logging, "_done", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log = logging.getLogger("ledgerline")
    log.handlers = [handler]
    log.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    log.propagate = False
    _configure_logging._done = True


log = logging.getLogger("ledgerline")
_configure_logging()


def log_event(event: str, **fields) -> None:
    payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event}
    payload.update({k: v for k, v in fields.items() if v is not None})
    log.info(json.dumps(payload, default=str))


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    # The UI is served from the same origin and loads no third-party scripts.
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
    ),
}


class RequestContextMiddleware(BaseHTTPMiddleware):
    """One id per request, echoed back and put on every log line."""

    async def dispatch(self, request, call_next):
        incoming = request.headers.get(REQUEST_ID_HEADER)
        request_id = incoming[:64] if incoming else uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log_event("request.failed", request_id=request_id, method=request.method,
                      path=request.url.path, duration_ms=round((time.perf_counter() - started) * 1000, 1))
            raise
        duration = round((time.perf_counter() - started) * 1000, 1)
        from .security import note_status
        note_status(response.status_code)
        response.headers[REQUEST_ID_HEADER] = request_id
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        if os.environ.get("APP_ENV", "").lower() == "production":
            response.headers.setdefault("Strict-Transport-Security",
                                        "max-age=31536000; includeSubDomains")
        log_event("request", request_id=request_id, method=request.method,
                  path=request.url.path, status=response.status_code,
                  duration_ms=duration, user_id=getattr(request.state, "user_id", None),
                  client=request.client.host if request.client else None)
        return response
