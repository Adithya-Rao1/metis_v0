"""Per-user rate limit for the /dockprep routes that start work (ligands, proteins, sites).

Uses the accounts limiter (`rate_limit`, Postgres fixed-window buckets, 429 `rate_limited` + Retry-After) and the
`rl_dockprep_user` tunable (METIS_ACCOUNTS_RL_DOCKPREP_USER). The dependency takes `current_user`, so an
unauthenticated request is rejected with 401 before it ever counts. Fail closed: without accounts, 401."""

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


def dockprep_limit(request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> None:
    if security is None:  # pragma: no cover
        raise HTTPException(status_code=401, detail="Authentication unavailable")
    cfg = get_config(request)
    rate_limit(get_factory(request), security.rl_key("user", "dockprep", str(user.id)), *cfg.rl_dockprep_user)


def depiction_limit(request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> None:
    """Own, higher per-user bucket for the cheap SMILES depiction (METIS_ACCOUNTS_RL_DEPICTION_USER, default 300 per
    900 s); separate from the work bucket so typing in the editor never spends the prep budget."""
    if security is None:  # pragma: no cover
        raise HTTPException(status_code=401, detail="Authentication unavailable")
    cfg = get_config(request)
    rate_limit(
        get_factory(request), security.rl_key("user", "depiction", str(user.id)), *cfg.rl_depiction_user
    )
