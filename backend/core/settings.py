"""Application settings. All secrets come from the environment; none has a real default."""

from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

PLACEHOLDER_MARKERS = ("changeme", "change-me", "placeholder", "example", "xxxx", "set-me", "your-")
_ANGLE_PLACEHOLDER = re.compile(r"<[^<>]*>")
# Database users that are never acceptable for the API (superuser / schema owner).
FORBIDDEN_DB_USERS = frozenset({"postgres", "metis_owner", "root", "admin", "superuser"})

# Fields that must be set (and not be placeholders) when METIS_ENV=production.
REQUIRED_SECRETS = (
    "database_url",
    "secret_key",
    "redis_url",
)
# The object store is optional: no backend code path uses it yet. Unset is fine; when any of the
# three is set they all must be, and none may be a placeholder.
OBJECT_STORE_FIELDS = ("object_store_endpoint", "object_store_access_key", "object_store_secret_key")


# HS512 needs a key at least as long as its 512-bit digest; we derive every key from METIS_SECRET_KEY.
MIN_SECRET_KEY_BYTES = 64


class SettingsError(ValueError):
    """Raised when production configuration is incomplete or unsafe."""


def _db_user_forbidden(url: str) -> bool:
    try:
        u = make_url(url)
    except Exception:  # noqa: BLE001 - unparsable URL: report generically, never echo it
        return True
    user = (u.username or str(u.query.get("user", ""))).lower()
    return user in FORBIDDEN_DB_USERS or "user" in u.query


class DbSettings(BaseSettings):
    """The database connection only. Processes that touch nothing but Postgres (the maintenance runner) load
    this instead of `Settings`, so they need METIS_DATABASE_URL and nothing else (F-128). Same URL rule."""

    model_config = SettingsConfigDict(env_prefix="METIS_", extra="ignore", hide_input_in_errors=True)

    env: Literal["development", "test", "production"] = "development"
    database_url: SecretStr | None = None
    db_pool_size: int = 5
    db_statement_timeout_ms: int = 30000

    @model_validator(mode="after")
    def _production_requires_database(self) -> DbSettings:
        if self.env != "production":
            return self
        raw = self.database_url.get_secret_value() if self.database_url else ""
        if not raw:
            raise SettingsError("refusing to start in production: METIS_DATABASE_URL is missing")
        if _db_user_forbidden(raw):
            raise SettingsError(
                "refusing to start in production: "
                "METIS_DATABASE_URL must not use the postgres superuser or schema owner"
            )
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="METIS_", extra="ignore", hide_input_in_errors=True)

    env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Secrets / connection strings: never defaulted to a usable value.
    database_url: SecretStr | None = None  # must connect as the least-privilege metis_app login role
    secret_key: SecretStr | None = None
    redis_url: SecretStr | None = None
    object_store_endpoint: str | None = None
    object_store_access_key: SecretStr | None = None
    object_store_secret_key: SecretStr | None = None
    object_store_bucket: str = "metis"

    # Lead Studio (Beta): the one non-loopback DynamicBind origin the service may call (a private GPU host).
    # Empty = loopback only. Never taken from a request. See docs/OPERATIONS.md.
    lead_dock_url: str | None = None
    # The launch flag METIS_ENABLE_LEAD_STUDIO (default off) is read only by lead_studio_enabled() below.
    # Launch flag (METIS_ENABLE_ATTRIBUTION): fragment attribution is OFF unless true (unvalidated, gate G3).
    # Off = never computed, absent from API responses, notes and the web. Read through attribution_enabled().
    enable_attribution: bool = False

    db_pool_size: int = 5
    db_statement_timeout_ms: int = 30000

    # Mail (backend/accounts/mailer.py). METIS_MAIL_BACKEND must be set explicitly in production, never
    # "console" there. Provider-agnostic SMTP; credentials come only from the environment.
    mail_backend: Literal["console", "smtp"] | None = None
    public_base_url: str | None = None  # https origin of the web site, used for emailed links
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "tls", "none"] = (
        "starttls"  # "none" (plaintext) is refused in production
    )
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_timeout_s: float = Field(default=10.0, ge=1.0, le=60.0)
    contact_to: str = "adithya@metis-bio.com"  # where POST /contact delivers

    @field_validator("mail_backend", mode="before")
    @classmethod
    def _blank_backend_is_unset(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v  # compose passes unset values as ""

    def mail_problems(self) -> list[str]:
        """Mail problems in production (none elsewhere). build_mailer() checks them when the app is created,
        so a production process never starts with a mailer that cannot deliver safely."""
        if self.env != "production":
            return []
        problems: list[str] = []
        if self.mail_backend is None:
            problems.append("METIS_MAIL_BACKEND must be set explicitly (smtp)")
        elif self.mail_backend == "console":
            problems.append("METIS_MAIL_BACKEND=console delivers nothing and is not allowed")
        else:
            if not (self.smtp_host or "").strip():
                problems.append("METIS_SMTP_HOST is missing")
            if not (self.smtp_from or "").strip():
                problems.append("METIS_SMTP_FROM is missing")
            if self.smtp_security == "none":
                problems.append("METIS_SMTP_SECURITY=none (plaintext SMTP) is not allowed")
            if bool(self.smtp_username) != bool(self.smtp_password and self.smtp_password.get_secret_value()):
                problems.append("METIS_SMTP_USERNAME and METIS_SMTP_PASSWORD must be set together")
        base = urlsplit(self.public_base_url or "")
        if base.scheme != "https" or not base.hostname:
            problems.append("METIS_PUBLIC_BASE_URL must be an https URL")
        return problems

    @model_validator(mode="after")
    def _production_requires_secrets(self) -> Settings:
        if self.env != "production":
            return self
        problems: list[str] = []
        for name in REQUIRED_SECRETS:
            val = getattr(self, name)
            raw = val.get_secret_value() if isinstance(val, SecretStr) else val
            if not raw:
                problems.append(f"METIS_{name.upper()} is missing")
            elif any(m in raw.lower() for m in PLACEHOLDER_MARKERS) or _ANGLE_PLACEHOLDER.search(raw):
                problems.append(f"METIS_{name.upper()} looks like a placeholder")
        given = {}
        for name in OBJECT_STORE_FIELDS:
            val = getattr(self, name)
            raw = val.get_secret_value() if isinstance(val, SecretStr) else val
            if raw:
                given[name] = raw
        if given and len(given) != len(OBJECT_STORE_FIELDS):
            problems.append(
                "METIS_OBJECT_STORE_ENDPOINT, _ACCESS_KEY and _SECRET_KEY must be set together or not at all"
            )
        for name, raw in given.items():
            if any(m in raw.lower() for m in PLACEHOLDER_MARKERS) or _ANGLE_PLACEHOLDER.search(raw):
                problems.append(f"METIS_{name.upper()} looks like a placeholder")
        if self.secret_key:
            key = self.secret_key.get_secret_value()
            if len(key.encode()) < MIN_SECRET_KEY_BYTES:
                problems.append(
                    f"METIS_SECRET_KEY must be at least {MIN_SECRET_KEY_BYTES} bytes "
                    '(generate one with: python -c "import secrets; print(secrets.token_urlsafe(64))")'
                )
            elif len(set(key)) < 4:
                problems.append("METIS_SECRET_KEY is trivially guessable")
        if self.database_url and _db_user_forbidden(self.database_url.get_secret_value()):
            problems.append("METIS_DATABASE_URL must not use the postgres superuser or schema owner")
        if os.environ.get("STUDIO_ALL_EDITS") == "1":
            problems.append(
                "STUDIO_ALL_EDITS=1 disables the Lead Studio demo-safe edit filter and is not allowed"
            )
        if problems:
            # Names only; never include secret values in the message.
            raise SettingsError("refusing to start in production: " + "; ".join(problems))
        return self


def lead_studio_enabled() -> bool:
    """Launch flag, default OFF. Read straight from the environment (not cached, no secrets needed) so
    building the app never fails on unrelated settings; create_app() fixes the value at app start."""
    return os.environ.get("METIS_ENABLE_LEAD_STUDIO", "").strip().lower() in {"1", "true", "yes", "on"}


def qsar_enabled() -> bool:
    """QSAR launch flag (METIS_ENABLE_QSAR), default OFF, read the same way as the Lead Studio flag."""
    return os.environ.get("METIS_ENABLE_QSAR", "").strip().lower() in {"1", "true", "yes", "on"}


def md_advanced_enabled() -> bool:
    """MD advanced mode flag (METIS_ENABLE_MD_ADVANCED), default OFF."""
    flag = os.environ.get("METIS_ENABLE_MD_ADVANCED", "")
    return flag.strip().lower() in {"1", "true", "yes", "on"}


def attribution_enabled() -> bool:
    """Launch flag, default OFF: fragment attribution has not passed validation gate G3. Read from the
    environment on every call (cheap, no secrets) so the model code, the API and GET /config agree."""
    return os.environ.get("METIS_ENABLE_ATTRIBUTION", "").strip().lower() in {"1", "true", "yes", "on"}


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        # Names/messages only; pydantic's default rendering can echo raw METIS_* input values.
        msgs = _validation_message(exc)
        raise SettingsError(msgs) from None


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'settings'}: {e['msg']}"
        for e in exc.errors(include_input=False, include_url=False, include_context=False)
    )


def get_db_settings() -> DbSettings:
    """Not cached: read once at process start by the processes that use it (nothing else calls it)."""
    try:
        return DbSettings()
    except ValidationError as exc:
        raise SettingsError(_validation_message(exc)) from None
