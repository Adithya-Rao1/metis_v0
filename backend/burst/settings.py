"""Burst settings, read from the environment on every call (cheap, no secrets logged). Mode `off` is the default."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

MODES = ("off", "static", "hetzner")
MIN_SECRET_LEN = 32
DEFAULT_SERVER_TYPE = "cpx42"  # 8 vCPU, 16 GB; cpx41 is not offered in nbg1
DEFAULT_TLS_NAME = "metis-worker"  # the name in the worker certificate; the worker has no DNS name of its own
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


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


# ---- Hetzner mode
def hcloud_token() -> str:
    t = os.environ.get("METIS_BURST_HCLOUD_TOKEN", "").strip()
    if not t:
        raise BurstConfigError("METIS_BURST_HCLOUD_TOKEN is required when METIS_BURST_MODE=hetzner")
    return t


def snapshot_id() -> str:
    v = os.environ.get("METIS_BURST_SNAPSHOT_ID", "").strip()
    if not v.isdigit():
        raise BurstConfigError("METIS_BURST_SNAPSHOT_ID must be the numeric id of the worker snapshot")
    return v


def firewall_id() -> int | None:
    """The Hetzner firewall that limits the worker port (8443, listening on every address) to the API host. Required in
    hetzner mode: there is no way to start a worker without one. Not used by the other modes."""
    v = os.environ.get("METIS_BURST_FIREWALL_ID", "").strip()
    if not v:
        if mode() == "hetzner":
            raise BurstConfigError(
                "METIS_BURST_FIREWALL_ID is required when METIS_BURST_MODE=hetzner (the worker port must not be open)"
            )
        return None
    if not v.isdigit() or int(v) < 1:
        raise BurstConfigError("METIS_BURST_FIREWALL_ID must be the numeric id of a Hetzner firewall")
    return int(v)


def port() -> int:
    return _int("METIS_BURST_PORT", 8443, 1024, 65535)


def _slug(name: str, default: str) -> str:
    v = os.environ.get(name, "").strip() or default
    if not _SLUG.match(v):
        raise BurstConfigError(f"{name} must be lowercase letters, digits and hyphens")
    return v


def server_type() -> str:
    return _slug("METIS_BURST_SERVER_TYPE", DEFAULT_SERVER_TYPE)


def location() -> str:
    return _slug("METIS_BURST_LOCATION", "nbg1")


def ca_file() -> str | None:
    """The worker's certificate, which the API host trusts instead of public CAs. Required in hetzner mode (the worker's
    certificate is self-signed); in any mode, a path that is set must be a readable file."""
    v = os.environ.get("METIS_BURST_CA_FILE", "").strip()
    if not v:
        if mode() == "hetzner":
            raise BurstConfigError(
                "METIS_BURST_CA_FILE (the worker certificate) is required when METIS_BURST_MODE=hetzner"
            )
        return None
    f = Path(v)
    if not f.is_file() or not os.access(f, os.R_OK):
        raise BurstConfigError("METIS_BURST_CA_FILE must be a readable file")
    _check_certificate_only(f)
    return v


_PEM_LABEL = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----")


def _check_certificate_only(f: Path) -> None:
    """The file is mounted into the app, so it must be the worker's PUBLIC certificate and nothing else: at least one
    certificate block and no other PEM block (a private key of any kind, or a key and certificate pasted together,
    is refused). Messages are fixed text: nothing from the file is ever echoed."""
    try:
        if f.stat().st_size > 65536:
            raise ValueError
        labels = _PEM_LABEL.findall(f.read_text(encoding="ascii"))
    except (
        OSError,
        ValueError,
    ):  # unreadable, too large, or not ASCII text (UnicodeDecodeError is a ValueError)
        raise BurstConfigError("METIS_BURST_CA_FILE must be a PEM certificate file") from None
    if any("PRIVATE KEY" in label for label in labels):
        raise BurstConfigError(
            "METIS_BURST_CA_FILE holds a private key: it must hold only the worker's public certificate"
        )
    if not labels or any(label != "CERTIFICATE" for label in labels):
        raise BurstConfigError("METIS_BURST_CA_FILE must hold only PEM CERTIFICATE blocks")


def tls_name() -> str | None:
    """The name the worker certificate is checked against. In hetzner mode the worker is reached by IP address and its
    certificate carries only DNS:metis-worker, so the default is that name; elsewhere it is used only if set."""
    v = os.environ.get("METIS_BURST_TLS_NAME", "").strip()
    if v:
        return v
    return DEFAULT_TLS_NAME if mode() == "hetzner" else None


def registry_manifest() -> Path:
    """The model manifest this host publishes (cards, hashes, timings; no weights). METIS_REGISTRY_DIR points at the folder
    holding it, which is how a container with a read-only image gets it; the default is the code's own admet/registry folder
    (the same place admet.registry.registry.REGISTRY_ROOT names)."""
    d = os.environ.get("METIS_REGISTRY_DIR", "").strip()
    return (Path(d) if d else Path(__file__).resolve().parents[2] / "admet" / "registry") / "manifest.json"


def _check_manifest() -> None:
    p = registry_manifest()
    try:
        models = json.loads(p.read_text()).get("models")
    except (OSError, ValueError, AttributeError):
        models = None
    if not models:
        raise BurstConfigError(
            "METIS_REGISTRY_DIR must hold a manifest.json that lists the published models: the API host checks the "
            "worker's answers against it, and without it no model could be served"
        )


def validate() -> None:
    """Everything the API host needs, checked at startup so a bad setting refuses to start instead of failing the first
    heavy job. Mode-aware: static needs a worker URL only; hetzner needs the Hetzner values and the certificate."""
    m = mode()
    if m == "off":
        return
    secret()
    idle_s(), boot_s(), max_uptime_s(), max_boots_per_day()
    ca_file()  # a path that is set must exist (and is required below in hetzner mode)
    if m == "static":
        worker_url()
        return
    hcloud_token()
    snapshot_id()
    firewall_id()
    port()
    server_type()
    location()
    tls_name()
    _check_manifest()
