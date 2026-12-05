"""Run QSAR jobs: a bounded, per-user-fair pool (same Scheduler shape as mdprep) whose tasks first download from ChEMBL
when asked (in this process, bounded: see chembl.py) and then run the worker in a child interpreter with a wall-clock
timeout. The training child gets no secrets and no network (see worker.py). `run_predict` loads a finished model in a
separate short-lived child."""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import os
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import chembl, limits, store, trust
from .errors import QsarError

log = logging.getLogger("metis.qsar")
_WORKER = str(Path(__file__).with_name("worker.py"))
MAX_RESULT_BYTES = 1024 * 1024
_ENV_PASS = ("PATH", "LANG", "LC_ALL")  # nothing else: no database URL, secret key or other METIS_* variable

_procs: dict[Path, subprocess.Popen] = {}
_procs_lock = threading.Lock()


def _child_env(d: Path | None = None, timeout: float = 300) -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_PASS if k in os.environ}
    t = str(limits.CHILD_THREADS)
    env.update(
        OMP_NUM_THREADS=t,
        OPENBLAS_NUM_THREADS=t,
        MKL_NUM_THREADS=t,
        METIS_QSAR_THREADS=t,
        METIS_QSAR_MEM=str(limits.CHILD_MEM_BYTES),
        METIS_QSAR_FSIZE=str(limits.MAX_JOB_BYTES),
        METIS_QSAR_CPU=str(int(timeout * limits.CHILD_THREADS) + 10),  # thread-time, so scaled by the threads
        MPLBACKEND="Agg",
        PYTHONHASHSEED="0",
    )
    if os.environ.get("METIS_QSAR_DEBUG") == "1":
        env["METIS_QSAR_DEBUG"] = "1"
    if d is not None:
        env["MPLCONFIGDIR"] = str(
            d / ".mpl"
        )  # matplotlib cache inside the job folder, never the home directory
    return env


def _spawn(
    argv: list[str], d: Path, timeout: float, stdin: bytes | None = None
) -> subprocess.CompletedProcess:
    """Child interpreter with -I (no user site, no PYTHON* variables, no cwd on the path), scrubbed environment, the
    job folder as cwd, killed at `timeout`. Registered in `_procs` so a delete or account deletion can kill it."""
    proc = subprocess.Popen(  # noqa: S603 # nosec B603 - fixed argv (-I worker), no shell, scrubbed env, timeout below
        [sys.executable, "-I", _WORKER, *argv],
        cwd=d,
        env=_child_env(d, timeout),
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    with _procs_lock:
        _procs[d] = proc
    try:
        out, _ = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        proc.communicate()
        raise
    finally:
        with _procs_lock:
            _procs.pop(d, None)
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, b"")


def _kill(proc: subprocess.Popen) -> None:
    with contextlib.suppress(OSError, ProcessLookupError):
        os.killpg(proc.pid, 9)
    with contextlib.suppress(OSError):
        proc.kill()


def cancel(d: Path) -> None:
    """Kill the child of a job that is being deleted (the folder is removed by the caller)."""
    with _procs_lock:
        proc = _procs.get(d)
    if proc is not None:
        _kill(proc)
    _purge_remote([d.name])


def cancel_owner(owner: str) -> None:
    oid = owner.replace("-", "")
    with _procs_lock:
        victims = [p for d, p in _procs.items() if d.parent.name == oid]
    for p in victims:
        _kill(p)
    with contextlib.suppress(OSError, ValueError, KeyError):
        _purge_remote(
            [
                d.name
                for d in store.owner_job_dirs(owner)
                if store.read_meta(d)["state"] in ("queued", "running")
            ]
        )


def _purge_remote(job_ids: list[str]) -> None:
    """With burst on, tell the worker to stop and delete its copy of these jobs. Fire and forget: it never boots a
    stopped worker, and a failure only means the worker's own time limit and sweep clean up instead."""
    from backend.burst import settings as burst

    if not job_ids or not burst.enabled():
        return

    def go() -> None:
        from backend.burst import runtime

        client = runtime.client()
        for jid in job_ids:
            client.purge(jid)

    threading.Thread(target=go, name="qsar-remote-purge", daemon=True).start()


def _fail(d: Path, code: str, message: str) -> None:
    with contextlib.suppress(OSError, ValueError, KeyError):
        store.update_meta(d, state="failed", error_code=code, error=message)


def _run(d: Path) -> None:
    meta = store.read_meta(d)
    params = meta["params"]
    if params["source"] == "chembl":
        store.update_meta(d, state="running", stage="fetching", started=time.time())
        try:
            info = chembl.fetch_activities(params["chembl_target"], params["activity_type"], d / "raw.csv")
        except QsarError as e:
            _fail(d, e.code, e.message)
            return
        att = chembl.attribution(
            params["chembl_target"],
            params["activity_type"],
            info.release,
            datetime.date.today().isoformat(),
        )
        store.update_meta(d, attribution=att, fetch={"rows": info.rows, "truncated": info.truncated})
    from backend.burst import settings as burst

    if burst.enabled():  # training runs on the worker VM; the job's state and files are handled the same way
        from backend.burst import runtime
        from backend.burst.launcher import get_launcher
        from backend.burst.remote_md import run_remote

        run_remote(
            "train",
            d,
            runtime.client(),
            get_launcher(),
            limits.TIMEOUTS_S[params["preset"]],
            kind="qsar",
            store=store,
            max_bytes=limits.MAX_JOB_BYTES,
        )
    else:
        _train_local(d)
    with contextlib.suppress(OSError, ValueError, KeyError):
        if d.is_dir() and store.read_meta(d)["state"] in (
            "queued",
            "running",
        ):  # ended without writing a result
            _fail(d, "limit", "The job exceeded a resource limit or failed.")


def _train_local(d: Path) -> None:
    try:
        _spawn(["train"], d, limits.TIMEOUTS_S[store.read_meta(d)["params"]["preset"]])
    except subprocess.TimeoutExpired:
        _fail(d, "timeout", "The job exceeded the time limit.")
        log.warning("qsar timeout")


def run_local(op: str, d: Path) -> None:
    """What the burst worker runs for a QSAR folder job. train: as on this host. predict: the request is in
    predict_in.json, the sandbox's result line goes to predict_out.json."""
    if op == "train":
        _train_local(d)
        with contextlib.suppress(OSError, ValueError, KeyError):
            if store.read_meta(d)["state"] in ("queued", "running"):
                _fail(d, "limit", "The job exceeded a resource limit or failed.")
        return
    try:
        r = _spawn(["predict"], d, limits.PREDICT_TIMEOUT_S, (d / "predict_in.json").read_bytes())
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith(b"METIS_RESULT:")), b"")
    except subprocess.TimeoutExpired:
        line = b'METIS_RESULT:{"error": {"code": "timeout", "message": "The prediction exceeded the time limit.", "status": 504}}'
    (d / "predict_out.json").write_bytes(line)


_predict_slots = threading.BoundedSemaphore(limits.PREDICT_SLOTS)


def run_predict(owner: str, jid: str, smiles: list[str]) -> list[dict]:
    """Predictions from a finished job's model, in a sandboxed child. The model path and digest are checked here
    (trust.check_model_file) and again by qsarkit before the file is unpickled."""
    d = store.job_dir(owner, jid)
    if d is None:
        raise QsarError("not_found", "Job not found.", 404)
    meta = store.read_meta(d)
    if meta["state"] != "done":
        raise QsarError("not_ready", "The model is not ready.", 409)
    trust.check_model_file(owner, jid, meta)
    if not _predict_slots.acquire(timeout=limits.PREDICT_QUEUE_WAIT_S):
        raise QsarError("busy", "Predictions are busy; try again shortly.", 503)
    try:
        from backend.burst import settings as burst

        if burst.enabled():  # never unpickle on this host a model the worker wrote
            from backend.burst import remote_qsar, runtime
            from backend.burst.launcher import get_launcher

            line: bytes | None = remote_qsar.predict(d, smiles, runtime.client(), get_launcher()) or None
        else:
            r = _spawn(["predict"], d, limits.PREDICT_TIMEOUT_S, json.dumps({"smiles": smiles}).encode())
            line = next((ln for ln in r.stdout.splitlines() if ln.startswith(b"METIS_RESULT:")), None)
    except subprocess.TimeoutExpired:
        raise QsarError("timeout", "The prediction exceeded the time limit.", 504) from None
    finally:
        _predict_slots.release()
    if line is None or len(line) > MAX_RESULT_BYTES:
        raise QsarError("limit", "The prediction failed.", 422)
    msg = json.loads(line[len(b"METIS_RESULT:") :])
    if "error" in msg:
        raise QsarError(msg["error"]["code"], msg["error"]["message"], int(msg["error"].get("status", 422)))
    return msg["ok"]


class Scheduler:
    """Bounded fair pool: at most `workers` jobs run at once, at most `per_user` of them for one owner (so one user
    never holds every worker), and at most `max_queued` jobs wait; submit beyond that is refused (503 busy). The
    owner is the job folder's parent name. A waiting job whose owner is at the limit is skipped, not blocked on."""

    def __init__(
        self,
        workers: int = limits.MAX_WORKERS,
        per_user: int = limits.MAX_RUNNING_PER_USER,
        max_queued: int = limits.MAX_QUEUED,
        run: Callable[[Path], None] | None = None,
    ) -> None:
        self.workers, self.per_user, self.max_queued = workers, per_user, max_queued
        self._run_fn = run
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="qsar")
        self._lock = threading.Lock()
        self._pending: deque[tuple[str, Path]] = deque()
        self._running = 0
        self._by_owner: dict[str, int] = {}

    def has_room(self) -> bool:
        with self._lock:
            return len(self._pending) < self.max_queued

    def submit(self, d: Path) -> None:
        with self._lock:
            if len(self._pending) >= self.max_queued:
                raise QsarError("busy", "The queue is full; try again later.", 503)
            self._pending.append((d.parent.name, d))
            self._pump()

    def _pump(self) -> None:  # call with the lock held
        while self._running < self.workers:
            for i, (owner, _d) in enumerate(self._pending):  # noqa: B007 - i is used after the loop
                if self._by_owner.get(owner, 0) < self.per_user:
                    break
            else:
                return
            owner, d = self._pending[i]
            del self._pending[i]
            self._running += 1
            self._by_owner[owner] = self._by_owner.get(owner, 0) + 1
            self._pool.submit(self._task, owner, d)

    def _task(self, owner: str, d: Path) -> None:
        try:
            (self._run_fn or _run)(d)
        except Exception as exc:  # noqa: BLE001 - a crashed runner must not leave the job queued forever
            log.error("qsar runner failed (%s)", type(exc).__name__)
            _fail(d, "job_failed", "The job failed.")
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


def submit(d: Path) -> None:
    _sched.submit(d)
