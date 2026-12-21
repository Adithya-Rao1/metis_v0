"""Downloads from RCSB only (https, allowlisted host, no redirects, size limit), enabled by the same switch as dockprep."""

from __future__ import annotations

import re
from pathlib import Path

from backend.dockprep.errors import DockprepError
from backend.dockprep.fetch import fetch_enabled, urllib_http_get, validate_pdb_id

from .errors import MdprepError
from .limits import MAX_UPLOAD_BYTES

_COMP_ID = re.compile(r"^[A-Za-z0-9]{1,5}$")


def check_pdb_id(pdb_id: str) -> str:
    try:
        return validate_pdb_id(pdb_id)
    except DockprepError as e:
        raise MdprepError(e.code, e.message, e.status) from None


def _get(url: str) -> bytes:
    if not fetch_enabled():
        raise MdprepError("fetch_disabled", "Fetch failed.", 503)
    try:
        return urllib_http_get(url, MAX_UPLOAD_BYTES, 30.0)
    except DockprepError as e:
        raise MdprepError(e.code, e.message, e.status) from None


def fetch_entry(pdb_id: str, dest: Path) -> Path:
    pid = check_pdb_id(pdb_id)
    out = dest / f"{pid}.cif"
    out.write_bytes(_get(f"https://files.rcsb.org/download/{pid}.cif"))
    return out


_SOLVENT = {"HOH", "WAT", "DOD"}
MAX_COMPONENTS = 12


def download_entry(pdb_id: str) -> tuple[bytes, dict[str, bytes]]:
    """Runs on the API host: the entry's mmCIF plus the definitions of its ligands (for their SMILES), so the burst worker
    never needs the internet. A ligand whose definition cannot be fetched is skipped; the job then asks for a SMILES."""
    import tempfile

    import gemmi

    with tempfile.TemporaryDirectory(prefix="mdfetch_") as td:
        dest = Path(td)
        raw = fetch_entry(pdb_id, dest).read_bytes()
        st = gemmi.make_structure_from_block(gemmi.cif.read_string(raw.decode("utf-8", "replace")).sole_block())
        names = sorted({r.name for ch in st[0] for r in ch if r.het_flag == "H" and r.name not in _SOLVENT})
        comps: dict[str, bytes] = {}
        for n in names[:MAX_COMPONENTS]:
            try:
                comps[n.upper()] = fetch_component(n, dest).read_bytes()
            except (MdprepError, OSError):
                continue
        return raw, comps


def fetch_component(comp_id: str, dest: Path) -> Path:
    if not _COMP_ID.match(comp_id or ""):
        raise MdprepError("bad_param", "Chemical component id is invalid.", 422)
    out = dest / f"{comp_id.upper()}.cif"
    out.write_bytes(_get(f"https://files.rcsb.org/ligands/download/{comp_id.upper()}.cif"))
    return out
