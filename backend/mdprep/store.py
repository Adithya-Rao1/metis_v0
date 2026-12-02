"""Job folders on disk: <root>/<owner>/<job>/ with meta.json. Folders are owner-scoped; any other owner gets None (404).

Job ids are random hex, never user input, and every path is built from ids this module generated or validated."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from .limits import RETENTION_DAYS

_ID = re.compile(r"^[0-9a-f]{32}$")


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


def purge_old(now: float | None = None) -> int:
    """Delete finished job folders older than the retention period; returns how many were removed."""
    cutoff = (now or time.time()) - RETENTION_DAYS * 86400
    n = 0
    for od in root().iterdir():
        for d in od.iterdir() if od.is_dir() else ():
            if (
                (d / "meta.json").is_file()
                and read_meta(d)["state"] in ("done", "failed")
                and read_meta(d)["created"] < cutoff
            ):
                shutil.rmtree(d, ignore_errors=True)
                n += 1
    return n
