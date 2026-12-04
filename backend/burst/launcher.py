"""Starting and stopping the worker VM. A Launcher makes sure a healthy worker exists (`ensure_running`) and removes it
when idle (`maybe_stop`). Jobs hold a lease while they run so the worker is never removed under them.

`Static` points at a worker that already runs (a tunnel to a box you keep, or a test) and never stops it; `Fake` is for
tests. The Hetzner launcher lives in hetzner.py."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Iterator

from . import settings


class BurstError(Exception):
    """A burst failure with a fixed code (never carries job content): unavailable, boot_timeout, timeout, refused,
    bad_response, budget, config."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class Launcher:
    """Base class: lease counting and the idle clock. Subclasses implement `_start` and `_stop`."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._active = 0
        self._last_used = clock()
        self.running = False

    # ---- to implement
    def _start(self) -> None:
        raise NotImplementedError

    def _stop(self) -> None:
        raise NotImplementedError

    def url(self) -> str:
        raise NotImplementedError

    # ---- shared
    def ensure_running(self) -> None:
        with self._lock:
            if not self.running:
                self._start()
                self.running = True
            self._last_used = self._clock()

    @contextlib.contextmanager
    def lease(self) -> Iterator[None]:
        """Hold the worker for the duration of one job: starts it if needed, keeps it from being stopped."""
        with self._lock:
            self._active += 1
        try:
            self.ensure_running()
            yield
        finally:
            with self._lock:
                self._active -= 1
                self._last_used = self._clock()

    def maybe_stop(self, now: float | None = None, idle_s: int | None = None) -> bool:
        """Stop the worker when nothing holds a lease and it has been idle for the idle window. True when stopped."""
        now = now if now is not None else self._clock()
        idle_s = settings.idle_s() if idle_s is None else idle_s
        with self._lock:
            if not self.running or self._active or now - self._last_used < idle_s:
                return False
            self._stop()
            self.running = False
            return True

    def shutdown(self) -> None:
        with self._lock:
            if self.running:
                self._stop()
                self.running = False


class StaticLauncher(Launcher):
    def __init__(self, base_url: str, **kw) -> None:
        super().__init__(**kw)
        self._url = base_url
        self.running = True  # not ours to start

    def url(self) -> str:
        return self._url

    def _start(self) -> None:
        return

    def _stop(self) -> None:
        return  # never stops a worker it did not start

    def maybe_stop(self, now: float | None = None, idle_s: int | None = None) -> bool:
        return False


class FakeLauncher(Launcher):
    def __init__(self, base_url: str = "http://127.0.0.1:1", fail: str | None = None, **kw) -> None:
        super().__init__(**kw)
        self._url, self.fail = base_url, fail
        self.starts = self.stops = 0

    def url(self) -> str:
        return self._url

    def _start(self) -> None:
        if self.fail:
            raise BurstError(self.fail)
        self.starts += 1

    def _stop(self) -> None:
        self.stops += 1


_launcher: Launcher | None = None
_guard = threading.Lock()


def get_launcher() -> Launcher:
    """The process-wide launcher for the configured mode (built once)."""
    global _launcher
    with _guard:
        if _launcher is None:
            m = settings.mode()
            if m == "static":
                _launcher = StaticLauncher(settings.worker_url())
            elif m == "hetzner":
                from .hetzner import HetznerLauncher

                _launcher = HetznerLauncher.from_env()
            else:
                raise BurstError("config", "burst mode is off")
        return _launcher


def reset_launcher() -> None:
    """Forget the process-wide launcher (tests and config reloads)."""
    global _launcher
    with _guard:
        _launcher = None
