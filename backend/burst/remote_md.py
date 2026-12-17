"""Run one job-folder op (MD prep, QSAR training) on the worker: send the job folder, run the same worker code there, merge the changed files and the
worker's meta back. The job's lifecycle on the API host (queued, running, done, failed, stale rules, purge, quotas) is
untouched; only where the child process runs changes."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

from backend.mdprep import store as mdprep_store
from backend.mdprep.limits import MAX_JOB_BYTES

from . import tarsafe
from .client import BurstClient
from .launcher import BurstError, Launcher

log = logging.getLogger("metis.burst")
SLACK_S = 600  # boot, transfer in and out, on top of the op's own timeout
_KEEP_LOCAL = {"id", "kind", "created", "params"}
_MESSAGES = {
    "busy": "Compute is busy right now. Try again in a few minutes.",
    "timeout": "The job exceeded the time limit.",
}


def _fail(store, d: Path, code: str) -> None:
    store.update_meta(
        d,
        state="failed",
        error_code="timeout" if code == "timeout" else "compute_unavailable",
        error=_MESSAGES.get(code, "Compute is unavailable right now. Try again in a few minutes."),
    )


def run_remote(
    op: str,
    d: Path,
    client: BurstClient,
    launcher: Launcher,
    op_timeout_s: float,
    *,
    kind: str = "mdprep",
    store=mdprep_store,
    max_bytes: int = MAX_JOB_BYTES,
) -> None:
    """Never raises for a burst failure: the job is marked failed with a fixed code instead. `store` is the job store
    of the feature (mdprep or qsar), `kind` the worker route."""
    job_id = d.name
    scratch = Path(tempfile.mkdtemp(prefix="metis-burst-"))
    sent = False
    try:
        store.update_meta(d, state="running", started=time.time())
        archive, result = scratch / "in.tar", scratch / "out.tar"
        tarsafe.pack_dir(d, archive)
        with launcher.lease():
            sent = True
            client.run_job(kind, op, job_id, archive, result, op_timeout_s + SLACK_S, max_bytes)
        if not d.is_dir():  # deleted while it ran: do not bring the folder back
            return
        _merge(store, d, result, scratch / "x", max_bytes)
    except BurstError as exc:
        log.warning("%s burst %s failed (%s)", kind, op, exc.code)
        with contextlib.suppress(OSError, ValueError, KeyError):
            _fail(store, d, exc.code)
    except (tarsafe.UnsafeArchive, OSError, ValueError, KeyError) as exc:
        log.warning("%s burst %s failed (%s)", kind, op, type(exc).__name__)
        with contextlib.suppress(OSError, ValueError, KeyError):
            _fail(store, d, "unavailable")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        if sent:
            client.purge(job_id)  # the worker deletes its copy itself; this covers a dropped connection


def _place(src: Path, dst: Path) -> None:
    """Move `src` onto `dst`. The scratch folder is in the temp directory and the job folder is often on another filesystem
    (a tmpfs /tmp and a job volume in the compose file), where os.replace fails with EXDEV: copy beside the target, then replace."""
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        part = dst.with_name(dst.name + ".part")
        shutil.copyfile(src, part)
        os.replace(part, dst)
        src.unlink()


def _merge(store, d: Path, result_tar: Path, scratch: Path, max_bytes: int) -> None:
    scratch.mkdir()
    tarsafe.extract_safe(result_tar, scratch, max_bytes)
    meta_file = scratch / "meta.json"
    if not meta_file.is_file():
        raise ValueError("the worker returned no meta")
    import json

    remote = json.loads(meta_file.read_text())
    for p in sorted(scratch.rglob("*")):
        if not p.is_file() or p == meta_file:
            continue
        rel = p.relative_to(scratch)
        target = d / rel
        if target.is_symlink():
            raise ValueError("refusing to write through a link")
        target.parent.mkdir(parents=True, exist_ok=True)
        _place(p, target)
        os.chmod(
            target, 0o600
        )  # private to this process, like files the local child writes; never a remote mode
    store.update_meta(d, **{k: v for k, v in remote.items() if k not in _KEEP_LOCAL})
