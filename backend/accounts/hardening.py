"""App-wide request hardening (pure ASGI): body-size cap that also counts chunked bodies (F-70), and
rejection of non-finite JSON constants (NaN/Infinity/-Infinity) before they can crash error rendering (F-66)."""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

DEFAULT_MAX_BODY = 2 * 1024 * 1024
DOCKPREP_MAX_BODY = 22 * 1024 * 1024
DOCKPREP_PREFIX = "/dockprep"
MDPREP_PREFIX = "/mdprep"
MDPREP_UPLOAD_MAX = (
    2 * 1024**3
)  # simulation outputs, streamed to disk by the route (which enforces its own per-file cap)
_MDPREP_UPLOAD = re.compile(r"^/mdprep/jobs/[0-9a-f]{32}/results/(prod\.xtc|prod\.tpr|em\.gro)$")


def max_body_for(path: str) -> int:
    for prefix in (DOCKPREP_PREFIX, MDPREP_PREFIX):
        if path == prefix or path.startswith(prefix + "/"):
            return DOCKPREP_MAX_BODY
    return DEFAULT_MAX_BODY


def is_streamed_upload(method: str, path: str) -> bool:
    """Result-file uploads are not buffered here (they can be gigabytes); the route streams them to disk under its own cap."""
    return method == "PUT" and bool(_MDPREP_UPLOAD.match(path))


class _NonFinite(ValueError):
    pass


def _reject_constant(name: str) -> Any:
    raise _NonFinite(name)


def has_non_finite_json(body: bytes) -> bool:
    try:
        json.loads(body, parse_constant=_reject_constant)
    except _NonFinite:
        return True
    except ValueError:  # malformed JSON / bad encoding: the framework reports it as usual
        return False
    return False


def _is_json(headers: list[tuple[bytes, bytes]]) -> bool:
    for k, v in headers:
        if k == b"content-type":
            return b"json" in v.lower()
    return False


class BodyGuardMiddleware:
    """Buffers each request body (bounded by the per-route cap), answers 413 / 422 itself, then replays it."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cap = max_body_for(scope.get("path", ""))
        headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
        if is_streamed_upload(scope.get("method", ""), scope.get("path", "")):
            for k, v in headers:
                if k == b"content-length" and (not v.isdigit() or int(v) > MDPREP_UPLOAD_MAX):
                    await self._reply(send, 413, "request body too large")
                    return
            await self.app(scope, receive, send)
            return
        for k, v in headers:
            if k == b"content-length":
                if not v.isdigit() or int(v) > cap:
                    await self._reply(send, 413, "request body too large")
                    return
        chunks: list[bytes] = []
        size = 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            part = msg.get("body", b"")
            size += len(part)
            if size > cap:
                await self._reply(send, 413, "request body too large")
                return
            chunks.append(part)
            if not msg.get("more_body", False):
                break
        body = b"".join(chunks)
        if body and _is_json(headers) and has_non_finite_json(body):
            await self._reply(
                send, 422, [{"type": "json_invalid", "loc": ["body"], "msg": "NaN/Infinity not allowed"}]
            )
            return
        sent = False

        async def replay() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _reply(send: Any, status: int, detail: Any) -> None:
        resp = JSONResponse({"detail": detail}, status_code=status, headers={"Connection": "close"})
        await resp({"type": "http"}, _never_receive, send)


async def _never_receive() -> dict:
    return {"type": "http.disconnect"}


async def _validation_handler(_request: Any, exc: RequestValidationError) -> JSONResponse:
    """Like FastAPI's default but drops echoed `input` values that cannot be rendered as strict JSON."""
    errors = []
    for e in exc.errors():
        e = dict(e)
        try:
            json.dumps(jsonable_encoder(e), allow_nan=False)
        except (ValueError, TypeError):
            e.pop("input", None)
            e.pop("ctx", None)
        errors.append(e)
    return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)


HSTS = b"max-age=63072000"  # this host only, no includeSubDomains (other names under the domain are not covered); no "preload"
NO_STORE = b"no-store"
_NO_STORE_PREFIXES = (
    "/auth",
    "/account",
    "/consents",
    "/projects",
    "/jobs",
    "/predictions",
    "/lead",
    "/dockprep",
)


class ResponseHeadersMiddleware:
    """API response headers (pure ASGI, so streaming responses pass through untouched).

    * `Cache-Control: no-store` on every response to a request that carries the session cookie and on the account
      routes, so a back/forward cache or a default-caching intermediary cannot keep one user's data after logout (F-133).
      A route that sets its own Cache-Control keeps it. The static web files are not served by this app.
    * `Strict-Transport-Security` when the request arrived over TLS: directly (scheme https) or, only with
      METIS_ACCOUNTS_TRUST_PROXY, as reported by the last X-Forwarded-Proto hop (F-132). The static site gets its own
      header from `web/_headers`.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    @staticmethod
    def _trust_proxy(scope: dict) -> bool:
        from backend.accounts.config import AccountsConfig

        state = scope["app"].state
        cfg = getattr(state, "accounts_config", None)
        if cfg is None:
            cfg = state.accounts_config = AccountsConfig()
        return bool(cfg.trust_proxy)

    def _is_tls(self, scope: dict, headers: dict[bytes, bytes]) -> bool:
        if scope.get("scheme") == "https":
            return True
        if self._trust_proxy(scope):
            proto = headers.get(b"x-forwarded-proto", b"").split(b",")[-1].strip().lower()
            return proto == b"https"
        return False

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        req = {k.lower(): v for k, v in scope.get("headers", [])}
        path = scope.get("path", "")
        has_session = b"metis_session=" in req.get(b"cookie", b"")
        no_store = has_session or path.startswith(_NO_STORE_PREFIXES)
        hsts = self._is_tls(scope, req)

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {k.lower() for k, _ in headers}
                if no_store and b"cache-control" not in names:
                    headers.append((b"cache-control", NO_STORE))
                if hsts and b"strict-transport-security" not in names:
                    headers.append((b"strict-transport-security", HSTS))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_middleware(BodyGuardMiddleware)
    app.add_middleware(ResponseHeadersMiddleware)
