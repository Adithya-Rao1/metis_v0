"""Reads the two admin_* database functions (migration 0010) and records each view in the audit log."""

from __future__ import annotations

import datetime as dt
import uuid

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.orm import Session


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TierCounts(_Out):
    free: int
    edu: int
    paid: int


class DayCount(_Out):
    day: dt.date
    count: int


class JobCount(_Out):
    kind: str
    state: str
    count: int


class Overview(_Out):
    accounts_total: int
    accounts_verified: int
    accounts_by_tier: TierCounts
    signups_by_day: list[DayCount]
    active_users_7d: int
    active_users_30d: int
    projects_total: int
    compounds_total: int
    predictions_total: int
    predictions_by_endpoint: dict[str, int]
    jobs_by_kind_state_30d: list[JobCount]


class AdminUser(_Out):
    email: str
    joined_at: dt.datetime
    email_verified: bool
    tier: str
    projects: int
    compounds: int
    predictions: int
    last_active: dt.datetime | None


class Users(_Out):
    users: list[AdminUser]


def overview(s: Session) -> Overview:
    return Overview.model_validate(s.execute(text("SELECT admin_overview()")).scalar_one())


def users(s: Session) -> Users:
    rows = s.execute(text("SELECT * FROM admin_users()")).mappings().all()
    return Users(users=[AdminUser.model_validate(dict(r)) for r in rows])


def audit_view(s: Session, actor: uuid.UUID, resource: str) -> None:
    s.execute(
        text("INSERT INTO audit_log (actor_id, action, resource) VALUES (:u, 'admin_view', :r)"),
        {"u": actor, "r": resource},
    )
