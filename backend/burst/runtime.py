"""Process-wide burst objects for the API host: the client, startup validation and the idle reaper."""

from __future__ import annotations

import logging
import os
import threading
from functools import lru_cache

from . import settings
from .client import BurstClient
from .launcher import get_launcher

log = logging.getLogger("metis.burst")
REMOTE_OPS = (
    "prepare",
    "analyze",
    "viewer",
)  # `inspect` is quick and stays local, so it never boots the worker


def validate() -> None:
    """Refuse to start on a bad burst configuration (called from create_app when the mode is not off)."""
    settings.mode()
    settings.secret()
    if settings.mode() == "static":
        settings.worker_url()
    settings.idle_s(), settings.boot_s(), settings.max_uptime_s(), settings.max_boots_per_day()


@lru_cache(maxsize=1)
def client() -> BurstClient:
    return BurstClient(
        settings.secret(),
        lambda: get_launcher().url(),
        os.environ.get("METIS_BURST_CA_FILE") or None,
        os.environ.get("METIS_BURST_TLS_NAME") or None,
    )


def reset() -> None:
    client.cache_clear()


def start_idle_reaper(interval_s: float = 30.0) -> threading.Event:
    """A daemon thread that stops the worker once it has been idle for METIS_BURST_IDLE_S. Set the returned event to end it."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval_s):
            try:
                if get_launcher().maybe_stop():
                    log.info("burst worker stopped after idling")
            except Exception as exc:  # noqa: BLE001 - the reaper must never die; class name only
                log.warning("burst idle check failed (%s)", type(exc).__name__)

    threading.Thread(target=loop, name="burst-idle", daemon=True).start()
    return stop
