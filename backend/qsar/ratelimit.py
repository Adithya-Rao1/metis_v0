"""Per-user rate limits for the /qsar routes that start work: the accounts limiter (Postgres fixed-window buckets, 429
`rate_limited` with Retry-After), the same mechanism and the same fail-closed behaviour as backend/dockprep/ratelimit.py.

Three buckets, each an AccountsConfig tunable: `rl_qsar_user` (new jobs), `rl_qsar_predict_user` (predictions) and
`rl_qsar_fetch_user` (jobs that download from ChEMBL; counted in addition to the job bucket, after the request has been
validated). The dependencies take `current_user`, so an unauthenticated request is rejected with 401 before it counts."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from backend.schemas.interfaces import UserCtx

from .auth import current_user

try:
    from backend.accounts import security
    from backend.accounts.deps import get_config, get_factory, rate_limit
except ImportError:  # pragma: no cover
    security = None  # type: ignore[assignment]


def _hit(request: Request, user: UserCtx, route: str, field: str) -> None:
    if security is None:  # pragma: no cover
        raise HTTPException(status_code=401, detail="Authentication unavailable")
    cfg = get_config(request)
    rate_limit(get_factory(request), security.rl_key("user", route, str(user.id)), *getattr(cfg, field))


def qsar_limit(request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> None:
    _hit(request, user, "qsar", "rl_qsar_user")


def qsar_predict_limit(request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> None:
    _hit(request, user, "qsar_predict", "rl_qsar_predict_user")


def fetch_limit(request: Request, user: UserCtx) -> None:
    """Called by the route once a ChEMBL job request is valid (the bucket must not be spent by bad requests)."""
    _hit(request, user, "qsar_fetch", "rl_qsar_fetch_user")
