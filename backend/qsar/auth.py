"""Auth dependency: the accounts `current_user`; if it is not importable the endpoints fail closed (401), never open."""

from __future__ import annotations

from fastapi import HTTPException

try:
    from backend.accounts.deps import current_user
except ImportError:  # pragma: no cover

    def current_user():  # type: ignore[misc]
        raise HTTPException(status_code=401, detail="Authentication unavailable")
