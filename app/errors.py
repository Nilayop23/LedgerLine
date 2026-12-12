"""One error shape for the whole API.

Every failure answers with the same keys:

    {"detail": "...", "code": "insufficient_funds", "request_id": "..."}

`detail` is kept exactly as it always was so existing clients (and the tests
that pin those strings) keep working; `code` is the stable machine-readable
name, and `request_id` ties the response to the log line.
"""
import re

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

# Detail strings that already start with a machine code ("hold_expired: ...")
_PREFIXED = re.compile(r"^([a-z_]+):\s")

STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "unprocessable",
    423: "locked",
    429: "rate_limited",
}


def code_for(status_code: int, detail: str) -> str:
    match = _PREFIXED.match(detail or "")
    if match:
        return match.group(1)
    if (detail or "").replace("-", "_").replace(" ", "_").isidentifier():
        return detail  # already a bare code like "invalid_credentials"
    return STATUS_CODES.get(status_code, "error")


def _payload(status_code: int, detail: str, request_id: str | None) -> dict:
    return {"detail": detail, "code": code_for(status_code, detail),
            "request_id": request_id}


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return JSONResponse(_payload(exc.status_code, detail,
                                 getattr(request.state, "request_id", None)),
                        status_code=exc.status_code, headers=exc.headers)


async def validation_exception_handler(request: Request, exc) -> JSONResponse:
    detail = "; ".join(
        f"{'.'.join(str(p) for p in err.get('loc', []))}: {err.get('msg', 'invalid')}"
        for err in exc.errors()
    ) or "invalid request"
    return JSONResponse(_payload(422, detail, getattr(request.state, "request_id", None)),
                        status_code=422)
