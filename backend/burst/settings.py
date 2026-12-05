"""Burst settings, read from the environment on every call (cheap, no secrets logged). Mode `off` is the default."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

MODES = ("off", "static", "hetzner")
MIN_SECRET_LEN = 32


class BurstConfigError(ValueError):
    pass


def mode() -> str:
    m = os.environ.get("METIS_BURST_MODE", "off").strip().lower() or "off"
    if m not in MODES:
        raise BurstConfigError(f"METIS_BURST_MODE must be one of {', '.join(MODES)}")
    return m


def enabled() -> bool:
    return mode() != "off"


def secret() -> bytes:
    s = os.environ.get("METIS_BURST_SECRET", "")
    if len(s) < MIN_SECRET_LEN:
        raise BurstConfigError(f"METIS_BURST_SECRET must be at least {MIN_SECRET_LEN} characters")
    return s.encode()


def worker_url() -> str:
    """Base URL of the worker. https always; plain http only for a loopback address (a tunnel or a test)."""
    u = os.environ.get("METIS_BURST_WORKER_URL", "").strip().rstrip("/")
    parts = urlsplit(u)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.path
        or parts.query
    ):
        raise BurstConfigError("METIS_BURST_WORKER_URL must be a bare http(s)://host[:port] address")
    if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise BurstConfigError("METIS_BURST_WORKER_URL must be https unless it is a loopback address")
    return u


def _int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        # empty (compose passes unset values as empty) means the default
        v = int(os.environ.get(name) or default)
    except ValueError:
        raise BurstConfigError(f"{name} must be an integer") from None
    if not lo <= v <= hi:
        raise BurstConfigError(f"{name} must be between {lo} and {hi}")
    return v


def idle_s() -> int:
    """How long the worker stays up after its last job."""
    return _int("METIS_BURST_IDLE_S", 600, 60, 6 * 3600)


def boot_s() -> int:
    """How long to wait for a started worker to answer /health before giving up and removing it."""
    return _int("METIS_BURST_BOOT_S", 240, 30, 1800)


def max_uptime_s() -> int:
    """Hard cap on one boot, whatever is running (cost guard)."""
    return _int("METIS_BURST_MAX_UPTIME_S", 6 * 3600, 600, 24 * 3600)


def max_boots_per_day() -> int:
    return _int("METIS_BURST_MAX_BOOTS_PER_DAY", 12, 1, 200)
