"""Accounts configuration. Secrets derive from METIS_SECRET_KEY; nothing has an unsafe default."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import threading
import unicodedata
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.core.settings import get_settings

log = logging.getLogger("metis.accounts")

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

    model_config = SettingsConfigDict(
        env_prefix="METIS_ACCOUNTS_", extra="ignore", populate_by_name=True, hide_input_in_errors=True
    )

    terms_version: str = Field(default="2026-01", validation_alias="METIS_TERMS_VERSION")
    bcrypt_cost: int = Field(default=12, ge=4, le=16)
    session_ttl_s: int = Field(
        default=36000, ge=60
    )  # 10 hours, no sliding refresh; also the CSRF cookie lifetime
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
    rl_contact_ip: tuple[int, int] = (5, 3600)
    rl_change_password_user: tuple[int, int] = (5, 900)
    rl_terms_accept_user: tuple[int, int] = (10, 900)
    rl_dockprep_user: tuple[int, int] = (30, 900)
    rl_depiction_user: tuple[int, int] = (300, 900)
    rl_qsar_user: tuple[int, int] = (10, 3600)  # POST /qsar/jobs
    rl_qsar_predict_user: tuple[int, int] = (60, 900)  # POST /qsar/jobs/{id}/predict
    rl_qsar_fetch_user: tuple[int, int] = (5, 3600)  # jobs that download from ChEMBL (counted in addition)
    rl_token: tuple[int, int] = (600, 900)  # calls per API token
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
    # METIS_INVITE_ALLOWLIST_FILE: path to a file with the same format (UTF-8, BOM allowed, at most 1 MB;
    # lines starting with '#' and trailing ' # comment' parts are ignored); merged with the inline value.
    # Re-parsed only when the file's mtime or size changes, so edits apply without a restart. An unreadable,
    # non-UTF-8 or oversized file yields nothing from it (fail closed).
    invite_allowlist_file: str = Field(default="", validation_alias="METIS_INVITE_ALLOWLIST_FILE")
    # METIS_ADMIN_EMAILS: same format as the inline allowlist; these verified accounts may open /admin/*.
    # Empty (the default) means nobody.
    admin_emails: str = Field(default="", validation_alias="METIS_ADMIN_EMAILS")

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
_COMMENT = re.compile(r"(?:^|\s)#.*$")  # a '#' that starts a line or follows whitespace, to end of line
INVITE_FILE_MAX_BYTES = 1_000_000
_file_cache: dict[str, tuple[object, frozenset[str]]] = {}
_file_lock = threading.Lock()


def _norm_invite(e: str) -> str:
    return unicodedata.normalize("NFKC", e).strip().lower()


def _parse_invites(raw: str) -> frozenset[str]:
    lines = (_COMMENT.sub("", line) for line in raw.splitlines())
    out = {_norm_invite(t) for line in lines for t in _SPLIT.split(line) if t}
    return frozenset(e for e in out if "@" in e and not e.startswith("@") and "*" not in e)


def _read_invite_file(path: str) -> frozenset[str]:
    """Parsed entries of the allowlist file, cached by (mtime, size). Fail closed: any problem yields nothing
    and is logged once per change of state (never with addresses)."""
    try:
        st = Path(path).stat()
        sig: object = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = ("unreadable",)
    with _file_lock:
        hit = _file_cache.get(path)
        if hit is not None and hit[0] == sig:
            return hit[1]
        entries: frozenset[str] = frozenset()
        problem = None
        if sig == ("unreadable",):
            problem = "cannot be read"
        else:
            try:
                with open(path, "rb") as fh:
                    data = fh.read(INVITE_FILE_MAX_BYTES + 1)
                if len(data) > INVITE_FILE_MAX_BYTES:
                    problem = "is larger than 1 MB and was ignored"
                else:
                    entries = _parse_invites(data.decode("utf-8-sig"))
            except (OSError, ValueError):
                problem = "cannot be read as UTF-8 text"
        if problem:
            log.warning("invite allowlist file %s; nothing was added from it", problem)
        _file_cache[path] = (sig, entries)
        return entries


def invite_entries(cfg: AccountsConfig) -> frozenset[str]:
    """The normalised exact-email allowlist (inline value plus file). Entries without an '@' are ignored."""
    out = _parse_invites(cfg.invite_allowlist)
    if cfg.invite_allowlist_file:
        out |= _read_invite_file(cfg.invite_allowlist_file)
    return out


def signup_allowed(cfg: AccountsConfig, email: str) -> bool:
    """True when sign-up is open, or `email` (already normalised) is on the allowlist."""
    if cfg.signup_mode == "open":
        return True
    return _norm_invite(email) in invite_entries(cfg)


def is_admin_email(cfg: AccountsConfig, email: str) -> bool:
    return _norm_invite(email) in _parse_invites(cfg.admin_emails)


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
