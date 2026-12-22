"""Job folders on disk: <root>/<owner>/<job>/ with meta.json. Folders are owner-scoped; any other owner gets None (404).

Job ids are random hex, never user input, and every path is built from ids this module generated or validated."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from . import limits
from .errors import MdprepError
from .limits import RETENTION_DAYS, STALE_AFTER_S

_ID = re.compile(r"^[0-9a-f]{32}$")

log = logging.getLogger("metis.mdprep")


def is_job_id(jid: str) -> bool:
    return bool(_ID.match(jid or ""))


def root() -> Path:
    p = Path(os.environ.get("METIS_MD_ROOT") or Path(tempfile.gettempdir()) / "metis_md")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _owner_dir(owner: str) -> Path:
    oid = owner.replace("-", "")
    if not _ID.match(oid):
        raise ValueError("owner id is not a uuid")
    return root() / oid


def new_job(owner: str, kind: str, params: dict) -> tuple[str, Path]:
    jid = uuid.uuid4().hex
    d = _owner_dir(owner) / jid
    d.mkdir(parents=True)
    d.chmod(0o700)
    write_meta(d, {"id": jid, "kind": kind, "state": "queued", "created": time.time(), "params": params})
    return jid, d


def write_input(d: Path, name: str, data: bytes) -> None:
    """The user's upload, readable by the service user only (the folder is 0700 as well; the umask must not widen either)."""
    fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def job_dir(owner: str, jid: str) -> Path | None:
    if not _ID.match(jid or ""):
        return None
    d = _owner_dir(owner) / jid
    return d if (d / "meta.json").is_file() else None


def read_meta(d: Path) -> dict:
    return json.loads((d / "meta.json").read_text())


def write_json(d: Path, name: str, data: object) -> None:
    """Atomic: a unique temp file in the folder (concurrent writers never share one), then rename over `name`."""
    fd, tmp = tempfile.mkstemp(dir=d, prefix=f"{name.split('.')[0]}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data))
        os.replace(tmp, d / name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_meta(d: Path, meta: dict) -> None:
    write_json(d, "meta.json", meta)


@contextlib.contextmanager
def _locked(d: Path):
    """Serialise read-modify-write of meta.json across threads and processes (API thread, worker child, purge)."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        yield
        return
    with open(d / ".meta.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def update_meta(d: Path, **fields) -> dict:
    """Merge fields into meta.json. Moving to running or done clears a stale error/error_code left by an earlier
    state (unless the same call sets them)."""
    with _locked(d):
        meta = read_meta(d)
        if fields.get("state") in ("running", "done"):
            for k in ("error", "error_code"):
                if k not in fields:
                    meta.pop(k, None)
        meta.update(fields)
        write_meta(d, meta)
        return meta


def _owner_jobs(owner: str) -> list[Path]:
    """Real job folders (generated id names; never *.deleting or the bilayer cache) of one owner."""
    od = _owner_dir(owner)
    if not _is_real_dir(od):
        return []
    try:
        return [d for d in od.iterdir() if _ID.match(d.name) and _is_real_dir(d)]
    except OSError:
        return []


def count_active(owner: str) -> int:
    n = 0
    for d in _owner_jobs(owner):
        try:
            if read_meta(d)["state"] in ("queued", "running"):
                n += 1
        except (OSError, ValueError, KeyError):
            continue
    return n


def count_jobs(owner: str) -> int:
    """All job folders the owner holds (any state), for the per-user job-count cap."""
    return len(_owner_jobs(owner))


def tree_bytes(p: Path) -> int:
    """Bytes of regular files under p (symlinks are not followed and not counted)."""
    total = 0
    stack = [p]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def user_bytes(owner: str) -> int:
    """Disk used by the owner's job folders (the shared bilayer cache is not counted against the user)."""
    return sum(tree_bytes(d) for d in _owner_jobs(owner))


_BOOKKEEPING = re.compile(r"^(meta\.json|\.meta\.lock|meta\..*\.tmp)$")


def newest_mtime(p: Path) -> float:
    """Latest modification time of any content file under p (0.0 when none or unreadable). The job's own bookkeeping
    (meta.json, its lock and temp files at the top level) and directory mtimes are ignored: a state change or a
    listing is not use of the data."""
    best = 0.0
    stack = [(p, True)]
    while stack:
        cur, top = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_symlink() or (top and _BOOKKEEPING.match(e.name)):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append((Path(e.path), False))
                        else:
                            best = max(best, e.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue
    return best


def _is_real_dir(p: Path) -> bool:
    return p.is_dir() and not p.is_symlink()


def _simulation_alive(d: Path, now: float | None = None) -> bool:
    """True while a simulation started from this folder may still be running (its job meta can already say done).
    os.kill(pid, 0) cannot see processes of another container (the maintenance service does not share the API's PID
    namespace), so a folder is ALSO live when run_state.json or run/run.log was modified within SIM_LIVE_S (24 h):
    the run script writes run.log continuously and run_state.json is written at start and stop."""
    from . import simulation

    now = now if now is not None else time.time()
    for f in (d / "run_state.json", d / "run" / "run.log"):
        try:
            if now - f.stat().st_mtime < limits.SIM_LIVE_S:
                return True
        except OSError:
            continue
    try:
        return simulation._running(d)
    except (OSError, ValueError, KeyError):
        return False


def _recently_touched(d: Path, now: float) -> bool:
    return now - newest_mtime(d) < limits.RECENT_S


def _referenced_prep_jobs() -> set[tuple[str, str]]:
    """(owner dir name, prep job id) pairs that a queued/running analyze/viewer job reads from."""
    refs: set[tuple[str, str]] = set()
    for d in _job_dirs():
        try:
            meta = read_meta(d)
            if meta["state"] in ("queued", "running") and (pj := (meta.get("params") or {}).get("prep_job")):
                refs.add((d.parent.name, str(pj)))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return refs


def _stale_since(meta: dict) -> float:
    """Clock for the stale check. A running job counts from `started` (queue wait excluded) and may run
    STALE_AFTER_S (6 h, twice the longest timeout). A queued job has no `started`: it counts from `created` and gets
    STALE_QUEUED_S (24 h) because up to MAX_QUEUED jobs can wait behind MAX_WORKERS workers for 3 h each."""
    if meta.get("started") is not None:
        return float(meta["started"]) + STALE_AFTER_S
    return float(meta["created"]) + limits.STALE_QUEUED_S


def reap_stale(now: float | None = None) -> int:
    """Mark queued/running jobs that outlived every timeout as failed (their worker is gone: the API was restarted
    or crashed), so the retention purge can remove them. Never touches a folder with a file modified within RECENT_S
    (its worker is evidently alive) or a prepared job that a queued/running job still reads. Returns how many."""
    now = now if now is not None else time.time()
    refs = _referenced_prep_jobs()
    n = 0
    for d in _job_dirs():
        try:
            meta = read_meta(d)
            if meta["state"] not in ("queued", "running") or _stale_since(meta) >= now:
                continue
            if (d.parent.name, d.name) in refs or _recently_touched(d, now):
                continue
            with _locked(d):
                meta = read_meta(d)  # re-check under the lock: it may have finished a moment ago
                if meta["state"] in ("queued", "running"):
                    meta.update(
                        state="failed",
                        error_code="stale",
                        error="The job was interrupted and did not finish.",
                    )
                    write_meta(d, meta)
                    n += 1
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return n


def _job_dirs() -> list[Path]:
    """Real <root>/<owner>/<job> directories with generated names and a real meta.json (symlinks never followed)."""
    base = Path(os.environ.get("METIS_MD_ROOT") or Path(tempfile.gettempdir()) / "metis_md")
    if not _is_real_dir(base):
        return []
    out: list[Path] = []
    try:
        owners = [od for od in base.iterdir() if _ID.match(od.name) and _is_real_dir(od)]
    except OSError:
        return []
    for od in owners:
        try:
            jobs = [d for d in od.iterdir() if _ID.match(d.name) and _is_real_dir(d)]
        except OSError:
            continue
        out += [d for d in jobs if (d / "meta.json").is_file() and not (d / "meta.json").is_symlink()]
    return out


_DELETING = re.compile(r"^[0-9a-f]{32}\.deleting$")


def _remove(d: Path) -> None:
    """Two-step delete: rename to <id>.deleting inside the owner folder (the job vanishes atomically, meta.json
    included), then rmtree. A failed rmtree leaves a .deleting folder that the next sweep removes."""
    gone = d.with_name(d.name + ".deleting")
    d.rename(gone)
    shutil.rmtree(gone)


def _sweep_leftovers(now: float) -> int:
    """Remove <id>.deleting folders (an interrupted delete) and job-id folders without a meta.json whose own mtime is
    older than the retention period (a crash between mkdir and the first write, or an old half-deleted job)."""
    cutoff = now - RETENTION_DAYS * 86400
    base = Path(os.environ.get("METIS_MD_ROOT") or Path(tempfile.gettempdir()) / "metis_md")
    if not _is_real_dir(base):
        return 0
    n = 0
    try:
        owners = [od for od in base.iterdir() if _ID.match(od.name) and _is_real_dir(od)]
    except OSError:
        return 0
    for od in owners:
        try:
            entries = [e for e in od.iterdir() if _is_real_dir(e)]
        except OSError:
            continue
        for e in entries:
            try:
                if _DELETING.match(e.name):
                    shutil.rmtree(e)
                    n += 1
                elif _ID.match(e.name) and not (e / "meta.json").exists() and e.stat().st_mtime < cutoff:
                    _remove(e)
                    n += 1
            except OSError:
                continue
    return n


def purge_old(now: float | None = None) -> int:
    """Delete finished job folders older than the retention period; returns how many were removed.
    First marks jobs whose worker is gone as failed so they expire too. Never removes a folder whose simulation may
    still be running, a prepared job that a queued/running analyze/viewer job reads from, or a folder with a file
    modified within RECENT_S (an upload or a job is using it). Leftover .deleting and meta-less folders are swept.

    Safe for a scheduled run: it never creates the root (a missing root is 0), only looks at real directories two
    levels down (<root>/<owner>/<job>; symlinks at either level are skipped, never followed or removed), only removes
    folders whose names are a generated id and whose meta.json says done/failed and old enough, and skips any
    folder it cannot read."""
    now = now if now is not None else time.time()
    reap_stale(now)
    cutoff = now - RETENTION_DAYS * 86400
    refs = _referenced_prep_jobs()
    n = 0
    for d in _job_dirs():
        try:
            meta = read_meta(d)
            if (
                meta["state"] in ("done", "failed")
                and float(meta["created"]) < cutoff
                and (d.parent.name, d.name) not in refs
                and not _simulation_alive(d, now)
                and not _recently_touched(d, now)
            ):
                _remove(d)
                n += 1
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return n + _sweep_leftovers(now)


def _children(owner: str, jid: str) -> list[Path]:
    """The owner's analysis and viewer jobs that read from prep job `jid`."""
    out = []
    for d in _owner_jobs(owner):
        try:
            if str((read_meta(d).get("params") or {}).get("prep_job")) == jid:
                out.append(d)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return out


def delete_job(owner: str, jid: str) -> int:
    """User-requested delete of one prep job and the analysis/viewer jobs made from it. Refused with 409 `busy` while
    the job or any of those is queued or running, or while its simulation is running (stop it first); nothing is
    removed in that case. Returns the number of job folders removed. Missing or foreign ids are 404."""
    d = job_dir(owner, jid)
    if d is None:
        raise MdprepError("not_found", "Job not found.", 404)
    from . import simulation

    group = [d, *_children(owner, jid)]
    for g in group:
        try:
            active = read_meta(g)["state"] in ("queued", "running")
        except (OSError, ValueError, KeyError):
            active = False
        if active:
            raise MdprepError(
                "busy", "This job is still running. Wait for it to finish, then delete it.", 409
            )
    try:
        sim = simulation._running(d)
    except (OSError, ValueError, KeyError):
        sim = False
    if sim:
        raise MdprepError(
            "busy", "A simulation is running for this job. Stop it first, then delete the job.", 409
        )
    n = 0
    for g in reversed(group):  # children first, then the prep job
        try:
            _remove(g)
            n += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            log.warning("mdprep job delete left a folder for the next sweep (%s)", type(exc).__name__)
    return n


def delete_owner(owner: str) -> int:
    """Account deletion: stop the user's running simulations and remove all their job folders. Returns how many job
    folders were removed. Only a real <root>/<owner hex> directory is touched (never a symlink or anything outside
    the root); a folder that cannot be removed now is left for the retention purge and reported by class name only."""
    oid = owner.replace("-", "")
    if not _ID.match(oid):
        raise ValueError("owner id is not a uuid")
    base = Path(os.environ.get("METIS_MD_ROOT") or Path(tempfile.gettempdir()) / "metis_md")
    od = base / oid
    if not _is_real_dir(base) or not _is_real_dir(od):
        return 0
    from . import simulation

    jobs = [d for d in od.iterdir() if _ID.match(d.name) and _is_real_dir(d)]
    for d in jobs:
        try:
            if simulation._running(d):
                simulation.stop(d)
        except Exception as exc:  # noqa: BLE001 - best effort: the folder is removed below either way
            log.warning("mdprep stop at account deletion failed (%s)", type(exc).__name__)
    n = len(jobs)
    for attempt in (1, 2):
        try:
            shutil.rmtree(od)
            return n
        except FileNotFoundError:
            return n
        except OSError as exc:
            if attempt == 2:
                log.error(
                    "mdprep owner folder not fully removed at account deletion (%s)", type(exc).__name__
                )
                return 0
            time.sleep(1.0)  # a stopped simulation may still be flushing its checkpoint
    return n
