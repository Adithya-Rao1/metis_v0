"""Downloads from RCSB only (https, allowlisted host, no redirects, size limit), enabled by the same switch as dockprep."""

from __future__ import annotations

import os
import re
from pathlib import Path

from backend.dockprep.errors import DockprepError
from backend.dockprep.fetch import urllib_http_get, validate_pdb_id

from .errors import MdprepError
from .limits import MAX_UPLOAD_BYTES

_COMP_ID = re.compile(r"^[A-Za-z0-9]{1,5}$")


def check_pdb_id(pdb_id: str) -> str:
    try:
        return validate_pdb_id(pdb_id)
    except DockprepError as e:
        raise MdprepError(e.code, e.message, e.status) from None


def _get(url: str) -> bytes:
    if os.environ.get("METIS_DOCKPREP_FETCH") != "1":
        raise MdprepError(
            "fetch_disabled", "Fetching from RCSB is not enabled on this server; upload the file.", 503
        )
    try:
        return urllib_http_get(url, MAX_UPLOAD_BYTES, 30.0)
    except DockprepError as e:
        raise MdprepError(e.code, e.message, e.status) from None


def fetch_entry(pdb_id: str, dest: Path) -> Path:
    pid = check_pdb_id(pdb_id)
    out = dest / f"{pid}.cif"
    out.write_bytes(_get(f"https://files.rcsb.org/download/{pid}.cif"))
    return out


def fetch_component(comp_id: str, dest: Path) -> Path:
    if not _COMP_ID.match(comp_id or ""):
        raise MdprepError("bad_param", "Chemical component id is invalid.", 422)
    out = dest / f"{comp_id.upper()}.cif"
    out.write_bytes(_get(f"https://files.rcsb.org/ligands/download/{comp_id.upper()}.cif"))
    return out
