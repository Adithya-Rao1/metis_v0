"""Run worker jobs in child interpreters, at most MAX_WORKERS at a time, with a wall-clock timeout per job."""

from __future__ import annotations

import logging
import os
import subprocess  # nosec B404 - fixed argv, no shell
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store, tools
from .limits import ANALYSIS_TIMEOUT_S, CHILD_MEM_BYTES, INSPECT_TIMEOUT_S, MAX_WORKERS, PREP_TIMEOUT_S

log = logging.getLogger("metis.mdprep")
_WORKER = str(Path(__file__).with_name("worker.py"))
_pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="mdprep")
TIMEOUTS = {
    "inspect": INSPECT_TIMEOUT_S,
    "prepare": PREP_TIMEOUT_S,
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


def submit(op: str, d: Path) -> None:
    _pool.submit(_run, op, d)
