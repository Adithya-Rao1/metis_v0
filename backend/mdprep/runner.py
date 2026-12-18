"""Run worker jobs in child interpreters, at most MAX_WORKERS at a time, with a wall-clock timeout per job."""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store, tools
from .errors import MdprepError
from .limits import (
    ANALYSIS_TIMEOUT_S,
    CHILD_MEM_BYTES,
    INSPECT_TIMEOUT_S,
    MAX_QUEUED,
    MAX_RUNNING_PER_USER,
    MAX_WORKERS,
    PREP_TIMEOUT_S,
)

log = logging.getLogger("metis.mdprep")
_WORKER = str(Path(__file__).with_name("worker.py"))
TIMEOUTS = {
    "inspect": INSPECT_TIMEOUT_S,
    "prepare": PREP_TIMEOUT_S,
    "advinspect": 300,  # PROPKA on a whole protein
    "analyze": ANALYSIS_TIMEOUT_S,
    "viewer": ANALYSIS_TIMEOUT_S,
}
_ENV_PASS = (
    "PATH",
    "AMBERHOME",
    "GMXLIB",
    "METIS_DOCKPREP_FETCH",
    "METIS_MD_ROOT",
    "METIS_MD_DEBUG",
    "METIS_PDB2PQR",
)


def _run(op: str, d: Path) -> None:
    """Run one op. With METIS_BURST_MODE on, the heavy ones (prepare, analyze, viewer) run on the worker VM instead;
    the job's state, files and limits are handled the same way either way."""
    from backend.burst import settings as burst

    if burst.enabled():
        from backend.burst import runtime

        if op in runtime.REMOTE_OPS:
            from backend.burst.launcher import get_launcher
            from backend.burst.remote_md import run_remote

            run_remote(op, d, runtime.client(), get_launcher(), TIMEOUTS[op])
            return
    _run_local(op, d)


def _run_local(op: str, d: Path) -> None:
    env = {k: os.environ[k] for k in _ENV_PASS if k in os.environ}
    env["PATH"] = tools.search_path()
    env["METIS_MD_MEM"] = str(CHILD_MEM_BYTES)
    try:
        subprocess.run(  # noqa: S603 # nosec B603 - fixed argv (-I worker), no shell, timeout, scrubbed env
            [sys.executable, "-I", _WORKER, op, str(d)],
            cwd=d,
            env=env,
            capture_output=True,
            timeout=TIMEOUTS[op],
            check=False,
        )
    except subprocess.TimeoutExpired:
        store.update_meta(d, state="failed", error_code="timeout", error="The job exceeded the time limit.")
        log.warning("mdprep timeout", extra={"op": op})
        return
    if store.read_meta(d)["state"] in ("queued", "running"):  # the child died without writing a result
        store.update_meta(
            d, state="failed", error_code="limit", error="The job exceeded a resource limit or failed."
        )


class Scheduler:
    """Bounded fair pool: at most `workers` jobs run at once, at most `per_user` of them for one owner (so one user
    never holds every worker), and at most `max_queued` jobs wait; submit beyond that is refused (503 busy). The
    owner is the job folder's parent name. A waiting job whose owner is at the limit is skipped, not blocked on."""

    def __init__(
        self,
        workers: int = MAX_WORKERS,
        per_user: int = MAX_RUNNING_PER_USER,
        max_queued: int = MAX_QUEUED,
        run: Callable[[str, Path], None] | None = None,
    ) -> None:
        self.workers, self.per_user, self.max_queued = workers, per_user, max_queued
        self._run_fn = run
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mdprep")
        self._lock = threading.Lock()
        self._pending: deque[tuple[str, str, Path]] = deque()
        self._running = 0
        self._by_owner: dict[str, int] = {}

    def has_room(self) -> bool:
        with self._lock:
            return len(self._pending) < self.max_queued

    def submit(self, op: str, d: Path) -> None:
        with self._lock:
            if len(self._pending) >= self.max_queued:
                raise MdprepError("busy", "The preparation queue is full; try again later.", 503)
            self._pending.append((d.parent.name, op, d))
            self._pump()

    def _pump(self) -> None:  # call with the lock held
        while self._running < self.workers:
            for i, (owner, _op, _d) in enumerate(self._pending):  # noqa: B007 - i is used after the loop
                if self._by_owner.get(owner, 0) < self.per_user:
                    break
            else:
                return
            owner, op, d = self._pending[i]
            del self._pending[i]
            self._running += 1
            self._by_owner[owner] = self._by_owner.get(owner, 0) + 1
            self._pool.submit(self._task, owner, op, d)

    def _task(self, owner: str, op: str, d: Path) -> None:
        try:
            (self._run_fn or _run)(op, d)
        except Exception as exc:  # noqa: BLE001 - a crashed runner must not leave the job queued forever
            log.error("mdprep runner failed (%s)", type(exc).__name__)
            with contextlib.suppress(OSError, ValueError, KeyError):
                store.update_meta(d, state="failed", error_code="job_failed", error="The job failed.")
        finally:
            with self._lock:
                self._running -= 1
                self._by_owner[owner] -= 1
                if not self._by_owner[owner]:
                    del self._by_owner[owner]
                self._pump()


_sched = Scheduler()


def has_room() -> bool:
    return _sched.has_room()


def submit(op: str, d: Path) -> None:
    _sched.submit(op, d)
