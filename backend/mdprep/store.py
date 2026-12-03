"""Job folders on disk: <root>/<owner>/<job>/ with meta.json. Folders are owner-scoped; any other owner gets None (404).

Job ids are random hex, never user input, and every path is built from ids this module generated or validated."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path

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
    write_meta(d, {"id": jid, "kind": kind, "state": "queued", "created": time.time(), "params": params})
    return jid, d


def job_dir(owner: str, jid: str) -> Path | None:
    if not _ID.match(jid or ""):
        return None
    d = _owner_dir(owner) / jid
    return d if (d / "meta.json").is_file() else None


def read_meta(d: Path) -> dict:
    return json.loads((d / "meta.json").read_text())


def write_meta(d: Path, meta: dict) -> None:
    tmp = d / "meta.json.tmp"
    tmp.write_text(json.dumps(meta))
    tmp.replace(d / "meta.json")


def update_meta(d: Path, **fields) -> dict:
    meta = read_meta(d)
    meta.update(fields)
    write_meta(d, meta)
    return meta


def count_active(owner: str) -> int:
    od = _owner_dir(owner)
    if not od.is_dir():
        return 0
    return sum(
        1
        for d in od.iterdir()
        if (d / "meta.json").is_file() and read_meta(d)["state"] in ("queued", "running")
    )


def _is_real_dir(p: Path) -> bool:
    return p.is_dir() and not p.is_symlink()


def _simulation_alive(d: Path) -> bool:
    """True while a simulation started from this folder is still running (its job meta can already say done)."""
    from . import simulation

    try:
        return simulation._running(d)
    except (OSError, ValueError, KeyError):
        return False


def reap_stale(now: float | None = None) -> int:
    """Mark queued/running jobs that outlived every timeout as failed (their worker is gone: the API was restarted
    or crashed), so the retention purge can remove them. Same safety rules as purge_old. Returns how many."""
    cutoff = (now if now is not None else time.time()) - STALE_AFTER_S
    n = 0
    for d in _job_dirs():
        try:
            meta = read_meta(d)
            if meta["state"] in ("queued", "running") and float(meta["created"]) < cutoff:
                update_meta(
                    d, state="failed", error_code="stale", error="The job was interrupted and did not finish."
                )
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


def purge_old(now: float | None = None) -> int:
    """Delete finished job folders older than the retention period; returns how many were removed.
    First marks jobs whose worker is gone (queued/running past STALE_AFTER_S) as failed so they expire too, and
    never removes a folder whose simulation is still running.

    Safe for a scheduled run: it never creates the root (a missing root is 0), only looks at real directories two
    levels down (<root>/<owner>/<job>; symlinks at either level are skipped, never followed or removed), only removes
    folders whose names are a generated id and whose meta.json says done/failed and old enough, and skips any
    folder it cannot read."""
    reap_stale(now)
    cutoff = (now if now is not None else time.time()) - RETENTION_DAYS * 86400
    n = 0
    for d in _job_dirs():
        try:
            meta = read_meta(d)
            if (
                meta["state"] in ("done", "failed")
                and float(meta["created"]) < cutoff
                and not _simulation_alive(d)
            ):
                shutil.rmtree(d)
                n += 1
        except (OSError, ValueError, KeyError, TypeError):
            continue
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
