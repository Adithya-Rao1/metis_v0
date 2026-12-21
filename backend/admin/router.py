"""GET /admin/overview and GET /admin/users. Every refusal is a plain 404 so the routes are not advertised."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session, sessionmaker

from backend.accounts.config import is_admin_email
from backend.accounts.deps import Session_, authed_session, get_config, get_factory
from backend.admin import service
from backend.core.db import request_session

router = APIRouter(prefix="/admin", tags=["admin"])


def current_admin(request: Request) -> Session_:
    try:
        sess = authed_session(request)
    except HTTPException:
        raise HTTPException(404) from None
    if not (sess.user.email_verified and is_admin_email(get_config(request), sess.email)):
        raise HTTPException(404)
    return sess


Admin = Annotated[Session_, Depends(current_admin)]
Factory = Annotated[sessionmaker[Session], Depends(get_factory)]


@router.get("/overview", response_model=service.Overview)
def overview(response: Response, admin: Admin, factory: Factory) -> service.Overview:
    response.headers["Cache-Control"] = "no-store"
    with request_session(factory, admin.user.id) as s:
        service.audit_view(s, admin.user.id, "overview")
        return service.overview(s)


@router.get("/users", response_model=service.Users)
def users(response: Response, admin: Admin, factory: Factory) -> service.Users:
    response.headers["Cache-Control"] = "no-store"
    with request_session(factory, admin.user.id) as s:
        service.audit_view(s, admin.user.id, "users")
        return service.users(s)
