"""Request-scoped dependencies: app wiring, CSRF, authentication (`current_user`), rate limiting.

Wiring lives on `app.state` (injectable): `session_factory`, `accounts_config`, `mailer`.
Identity reaches Postgres only through `backend.core.db.request_session` (SET LOCAL semantics).
"""

from __future__ import annotations

import hmac
import json
import logging
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.accounts import security
from backend.accounts.config import COOKIE_CSRF, COOKIE_SESSION, CSRF_HEADER, AccountsConfig, signup_allowed
from backend.accounts.mailer import ConsoleMailer, Mailer
from backend.core.db import make_engine, make_session_factory, request_session
from backend.schemas.interfaces import UserCtx

log = logging.getLogger("metis.accounts")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
TERMS_DOCS = ("terms", "privacy", "disclaimer")
_lock = threading.Lock()


def get_config(request: Request) -> AccountsConfig:
    """The config built once in create_app(); a bare app (tests) builds it on first use."""
    cfg = getattr(request.app.state, "accounts_config", None)
    if cfg is None:
        with _lock:
            cfg = getattr(request.app.state, "accounts_config", None)
            if cfg is None:
                cfg = request.app.state.accounts_config = AccountsConfig()
    return cfg


def get_factory(request: Request) -> sessionmaker[Session]:
    f = getattr(request.app.state, "session_factory", None)
    if f is None:
        with _lock:
            f = getattr(request.app.state, "session_factory", None)
            if f is None:
                f = request.app.state.session_factory = make_session_factory(make_engine())
    return f


def get_mailer(request: Request) -> Mailer:
    m = getattr(request.app.state, "mailer", None)
    if m is None:
        m = request.app.state.mailer = ConsoleMailer()
    return m


def client_ip(request: Request, cfg: AccountsConfig) -> str:
    if cfg.trust_proxy:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[-1].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def csrf_bind(request: Request) -> str:
    """CSRF tokens are bound to the session jti when a valid session cookie is present, else to "anon"."""
    token = request.cookies.get(COOKIE_SESSION)
    claims = security.read_session_token(token) if token else None
    return claims["jti"] if claims else security.ANON_BIND


def csrf_protect(request: Request) -> None:
    """Double-submit check on every mutating request, including pre-login ones."""
    if request.method in SAFE_METHODS:
        return
    cfg = get_config(request)
    if _bearer(request) is not None and COOKIE_SESSION not in request.cookies:
        return  # a bearer token is not an ambient credential, so there is nothing to forge
    if not security.csrf_valid(
        request.cookies.get(COOKIE_CSRF),
        request.headers.get(CSRF_HEADER),
        csrf_bind(request),
        cfg.session_ttl_s,
    ):
        raise HTTPException(403, "csrf_failed")


PURGE_PROBABILITY = 0.01


def purge_expired_buckets(factory: sessionmaker[Session]) -> int:
    """Opportunistic cleanup (F-65) through rate_limit_purge(): the 2 h floor is enforced inside the database,
    so the app role cannot delete live buckets. Never raises."""
    try:
        with request_session(factory, None) as s:
            return int(s.execute(text("SELECT rate_limit_purge()")).scalar_one() or 0)
    except Exception:  # best effort; the limiter must keep working
        log.warning("rate_limit_bucket purge failed")
        return 0


def rate_limit(factory: sessionmaker[Session], key_hash: str, limit: int, window_s: int) -> None:
    """Fixed-window counter via rate_limit_hit (own transaction so a rejected request still counts)."""
    window_start = int(time.time()) // window_s * window_s
    with request_session(factory, None) as s:
        hits = s.execute(
            text("SELECT rate_limit_hit(:k, to_timestamp(:w))"), {"k": key_hash, "w": window_start}
        ).scalar_one()
    if random.random() < PURGE_PROBABILITY:
        purge_expired_buckets(factory)
    if hits > limit:
        retry = max(1, window_s - (int(time.time()) - window_start))
        raise HTTPException(429, "rate_limited", headers={"Retry-After": str(retry)})


@dataclass(frozen=True)
class Session_:
    user: UserCtx
    jti: uuid.UUID
    exp: int
    email: str = ""  # normalised address, for the invite check on domain routes
    token_id: uuid.UUID | None = None  # set when the request authenticated with an API token


TOKEN_PREFIX = "mts_"
# Routes no token may reach, whatever its scopes: identity, account and data deletion, admin, token management.
TOKEN_BLOCKED = ("/auth", "/account", "/admin", "/consents", "/terms")
JOB_STARTS = ("/predict", "/jobs", "/analysis", "/simulation", "/viewer", "/audit", "/protocol", "/advinspect")


def is_bearer(request: Request) -> bool:
    return _bearer(request) is not None and COOKIE_SESSION not in request.cookies


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization", "")
    if h[:7].lower() != "bearer ":
        return None
    t = h[7:].strip()
    return t if t.startswith(TOKEN_PREFIX) else None


def _tool_tag(request: Request) -> dict[str, str]:
    t = request.headers.get("x-mcp-tool", "")
    return {"tool": t} if re.fullmatch(r"[a-z_]{1,40}", t) else {}


def token_scope_needed(method: str, path: str) -> str:
    if method in SAFE_METHODS:
        return "read"
    return "run" if method == "POST" and any(path.endswith(x) or x + "/" in path for x in JOB_STARTS) else "write"


def _authenticate_token(request: Request, raw: str) -> Session_:
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    if any(path == b or path.startswith(b + "/") for b in TOKEN_BLOCKED):
        raise HTTPException(403, "token_not_allowed")
    factory = get_factory(request)
    with request_session(factory, None) as s:
        hit = s.execute(text("SELECT id, owner_id, scopes FROM api_token_lookup(:h)"), {"h": security.token_hash(raw)}).one_or_none()
    if hit is None:
        raise HTTPException(401, "not_authenticated")
    need = token_scope_needed(request.method, path)
    rank = {"read": 0, "write": 1, "run": 2}
    if max(rank[x] for x in hit.scopes) < rank[need]:
        raise HTTPException(403, "token_scope")
    rate_limit(factory, security.rl_key("token", "api", str(hit.id)), *get_config(request).rl_token)
    with request_session(factory, hit.owner_id) as s:
        row = s.execute(
            text("SELECT tier, email_verified_at IS NOT NULL AS v, email_lower FROM app_user WHERE id = :u AND deleted_at IS NULL"),
            {"u": hit.owner_id},
        ).one_or_none()
        if row is None or not row.v:
            raise HTTPException(401, "not_authenticated")
        s.execute(
            text("INSERT INTO audit_log (actor_id, action, resource, detail) VALUES (:u, 'api_token_call', :r, CAST(:d AS jsonb))"),
            {"u": hit.owner_id, "r": f"api_token:{hit.id}", "d": json.dumps({"m": request.method, "route": path, **_tool_tag(request)})},
        )
    return Session_(UserCtx(id=hit.owner_id, tier=row.tier, email_verified=True), hit.id, 0, row.email_lower, hit.id)


def _authenticate(request: Request) -> Session_:
    raw = _bearer(request)
    if raw is not None and COOKIE_SESSION not in request.cookies:
        return _authenticate_token(request, raw)
    token = request.cookies.get(COOKIE_SESSION)
    claims = security.read_session_token(token) if token else None
    if claims is None:
        raise HTTPException(401, "not_authenticated")
    uid, jti = uuid.UUID(claims["sub"]), uuid.UUID(claims["jti"])
    factory = get_factory(request)
    with request_session(factory, None) as s:
        revoked = s.execute(text("SELECT session_is_revoked(:j)"), {"j": jti}).scalar_one()
    if revoked:
        raise HTTPException(401, "not_authenticated")
    with request_session(factory, uid) as s:
        row = s.execute(
            text(
                "SELECT tier, email_verified_at IS NOT NULL AS v, password_hash, email_lower FROM app_user "
                "WHERE id = :u AND deleted_at IS NULL"
            ),
            {"u": uid},
        ).one_or_none()
    if row is None or not row.v:
        raise HTTPException(401, "not_authenticated")
    pwv = claims.get("pwv")  # absent only on tokens we no longer issue; present tokens die on password change
    if pwv is not None and not hmac.compare_digest(str(pwv), security.pw_version(row.password_hash)):
        raise HTTPException(401, "not_authenticated")
    return Session_(
        UserCtx(id=uid, tier=row.tier, email_verified=row.v), jti, int(claims["exp"]), row.email_lower
    )


def authed_session(request: Request) -> Session_:
    """CSRF + authentication; no terms check (re-accept, logout, deletion use this)."""
    csrf_protect(request)
    return _authenticate(request)


def current_user_no_terms(request: Request) -> UserCtx:
    return authed_session(request).user


def terms_current(factory: sessionmaker[Session], uid: uuid.UUID, required: str) -> bool:
    with request_session(factory, uid) as s:
        rows = s.execute(
            text("SELECT document, version FROM terms_current WHERE owner_id = :u"), {"u": uid}
        ).all()
    have: dict[str, Any] = {r.document: r.version for r in rows}
    return all(have.get(d) == required for d in TERMS_DOCS)


def current_user(request: Request) -> UserCtx:
    """FastAPI dependency for every authenticated domain route (projects, compounds, predictions, ranking, exports,
    dockprep, Lead Studio, consents, data export).

    Every method requires the current terms version (403 `terms_reacceptance_required` until re-accepted), reads
    included (F-123). Mutating methods additionally require a valid CSRF double-submit. The routes a user needs in order
    to accept, leave or delete (`/auth/*`, `/account`, `/terms/accept`, `DELETE /account/data`) use `current_user_no_terms`
    or `authed_session` instead.
    """
    sess = authed_session(request)
    if not signup_allowed(get_config(request), sess.email):
        # Invite-only mode and the address was taken off the list: the account and its data stay, but every domain route
        # is closed. Login, the account page, the data export (current_user_any_invite) and DELETE /account/data
        # (authed_session) still work, so the person can leave and take or erase their data. Adding the address back
        # restores access.
        raise HTTPException(403, "invite_withdrawn")
    return _require_terms(request, sess)


def current_user_any_invite(request: Request) -> UserCtx:
    """Like `current_user` (terms and CSRF enforced) but without the invite check: the data export, which a person whose
    invitation was withdrawn must still be able to use."""
    return _require_terms(request, authed_session(request))


def _require_terms(request: Request, sess: Session_) -> UserCtx:
    if not terms_current(get_factory(request), sess.user.id, get_config(request).terms_version):
        raise HTTPException(403, "terms_reacceptance_required")
    return sess.user
