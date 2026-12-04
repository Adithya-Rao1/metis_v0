"""Accounts configuration. Secrets derive from METIS_SECRET_KEY; nothing has an unsafe default."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import re
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.core.settings import get_settings

COOKIE_SESSION = "metis_session"
COOKIE_CSRF = "metis_csrf"
CSRF_HEADER = "X-CSRF-Token"
JWT_ALG = "HS256"
JWT_ISSUER = "metis"
# rate_limit_purge() (migration 0004) deletes buckets older than 2 hours. A longer window would be
# silently reset by the purge, so a configured window must not exceed that floor (F-134). Raising it
# needs a migration first.
RATE_LIMIT_PURGE_FLOOR_S = 7200


class AccountsConfig(BaseSettings):
    """Tunables (env prefix METIS_ACCOUNTS_). The required terms version is METIS_TERMS_VERSION."""

    model_config = SettingsConfigDict(env_prefix="METIS_ACCOUNTS_", extra="ignore", populate_by_name=True)

    terms_version: str = Field(default="2026-01", validation_alias="METIS_TERMS_VERSION")
    bcrypt_cost: int = Field(default=12, ge=4, le=16)
    session_ttl_s: int = Field(default=3600, ge=60)
    verify_ttl_hours: int = Field(default=24, ge=1, le=24)
    cookie_secure: bool = True
    trust_proxy: bool = False  # honour the last X-Forwarded-For hop only behind our own proxy
    # (limit, window_seconds)
    rl_register_ip: tuple[int, int] = (10, 3600)
    rl_register_email: tuple[int, int] = (3, 3600)
    rl_login_ip: tuple[int, int] = (30, 300)
    rl_login_email: tuple[int, int] = (10, 900)
    rl_verify_ip: tuple[int, int] = (20, 900)
    rl_delete_user: tuple[int, int] = (5, 900)
    rl_resend_ip: tuple[int, int] = (10, 3600)
    rl_resend_email: tuple[int, int] = (3, 3600)
    rl_forgot_ip: tuple[int, int] = (10, 3600)
    rl_forgot_email: tuple[int, int] = (3, 3600)
    rl_reset_ip: tuple[int, int] = (20, 900)
    rl_change_password_user: tuple[int, int] = (5, 900)
    rl_terms_accept_user: tuple[int, int] = (10, 900)
    rl_dockprep_user: tuple[int, int] = (30, 900)
    rl_depiction_user: tuple[int, int] = (300, 900)
    reset_ttl_s: int = Field(default=3600, ge=60, le=86400)
    # Invite-only sign-up. METIS_SIGNUP_MODE = open | allowlist. The default is "allowlist" (safe): when the
    # variable is unset, sign-up is NOT open, and with an empty allowlist nobody can register. An unknown
    # value fails startup.
    signup_mode: Literal["open", "allowlist"] = Field(
        default="allowlist", validation_alias="METIS_SIGNUP_MODE"
    )
    # METIS_INVITE_ALLOWLIST: comma/semicolon/whitespace/newline separated exact emails. Case-insensitive,
    # NFKC-normalised. No wildcards or domain entries: "@example.org" or "*@x" never match anything.
    invite_allowlist: str = Field(default="", validation_alias="METIS_INVITE_ALLOWLIST")
    # METIS_INVITE_ALLOWLIST_FILE: path to a file with the same format; merged with the inline value, read per
    # call so edits apply without a restart. An unreadable file yields nothing from it (fail closed).
    invite_allowlist_file: str = Field(default="", validation_alias="METIS_INVITE_ALLOWLIST_FILE")

    @model_validator(mode="after")
    def _windows_fit_the_purge_floor(self) -> AccountsConfig:
        for name in type(self).model_fields:
            if not name.startswith("rl_"):
                continue
            limit, window = getattr(self, name)
            if limit < 1:
                raise ValueError(f"{name}: the limit must be at least 1")
            if not 1 <= window <= RATE_LIMIT_PURGE_FLOOR_S:
                raise ValueError(
                    f"{name}: the window must be 1..{RATE_LIMIT_PURGE_FLOOR_S} seconds "
                    "(rate_limit_purge() deletes buckets older than 2 hours)"
                )
        return self


_SPLIT = re.compile(r"[,;\s]+")


def _norm_invite(e: str) -> str:
    return unicodedata.normalize("NFKC", e).strip().lower()


def invite_entries(cfg: AccountsConfig) -> frozenset[str]:
    """The normalised exact-email allowlist (inline value plus file). Entries without an '@' are ignored."""
    raw = cfg.invite_allowlist
    if cfg.invite_allowlist_file:
        # fail closed: nothing is added from an unreadable file
        with contextlib.suppress(OSError):
            raw += "\n" + Path(cfg.invite_allowlist_file).read_text(encoding="utf-8")
    out = {_norm_invite(t) for t in _SPLIT.split(raw) if t}
    return frozenset(e for e in out if "@" in e and not e.startswith("@") and "*" not in e)


def signup_allowed(cfg: AccountsConfig, email: str) -> bool:
    """True when sign-up is open, or `email` (already normalised) is on the allowlist."""
    if cfg.signup_mode == "open":
        return True
    return _norm_invite(email) in invite_entries(cfg)


def _derive(label: bytes) -> bytes:
    key = get_settings().secret_key
    if key is None or not key.get_secret_value():
        raise RuntimeError("METIS_SECRET_KEY is not set")
    return hmac.new(key.get_secret_value().encode(), b"metis-accounts:" + label, hashlib.sha256).digest()


def jwt_key() -> bytes:
    return _derive(b"jwt")


def csrf_key() -> bytes:
    return _derive(b"csrf")


def pepper() -> bytes:
    """Server-side pepper for rate-limit key hashing; raw IPs/emails are never stored."""
    return _derive(b"rate-limit-pepper")
