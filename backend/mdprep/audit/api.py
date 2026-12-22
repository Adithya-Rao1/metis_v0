"""Request models and per-job persistence of the MD audit, which is optional and never blocks a build. A report is stored with the hash of the input it was computed for."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.mdprep import store
from backend.mdprep.audit import engine
from backend.mdprep.audit.schema import AuditReport
from backend.mdprep.errors import MdprepError

AUDIT_FILE = "audit.json"
INPUT_NAMES = ("input.cif", "input.pdb")
TOPOLOGY_NAMES = ("run/lig/LIG.mol2", "lig/LIG.mol2")  # a prepare job builds inside run/


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuditReq(_Base):
    ph: float = Field(default=7.0, ge=0, le=14)


class DecisionsReq(_Base):
    decisions: dict[Annotated[str, Field(max_length=100)], Annotated[str, Field(max_length=40)]] = Field(
        max_length=500
    )


class StoredAudit(BaseModel):
    input_hash: str
    ph: float
    report: AuditReport


def input_hash(data: bytes, ph: float, topology: bytes = b"") -> str:
    h = hashlib.sha256(f"{ph!r}\0".encode())
    h.update(data)
    h.update(b"\0" + topology)
    return h.hexdigest()


def structure_path(d: Path) -> Path:
    for name in INPUT_NAMES:
        if (d / name).is_file():
            return d / name
    raise MdprepError("no_input", "The job has no staged structure.", 409)


def topology_path(d: Path) -> Path | None:
    return next((d / name for name in TOPOLOGY_NAMES if (d / name).is_file()), None)


def topology_bytes(d: Path) -> bytes:
    mol2 = topology_path(d)
    if mol2 is None:
        return b""
    frcmod = mol2.with_suffix(".frcmod")
    return mol2.read_bytes() + (frcmod.read_bytes() if frcmod.is_file() else b"")


def current_hash(d: Path, ph: float) -> str:
    return input_hash(structure_path(d).read_bytes(), ph, topology_bytes(d))


def load(d: Path) -> StoredAudit | None:
    try:
        return StoredAudit.model_validate_json((d / AUDIT_FILE).read_text())
    except (OSError, ValidationError):
        return None  # an unreadable report counts as no report: the gate stays closed


def _save(d: Path, stored: StoredAudit) -> AuditReport:
    store.write_json(d, AUDIT_FILE, stored.model_dump(mode="json"))
    return stored.report


def decisions_of(report: AuditReport) -> dict[str, str]:
    return {f.id: f.decision for f in report.faults if f.decision}


def _audit(d: Path, key: str, ph: float, decisions: dict[str, str]) -> AuditReport:
    report = engine.run_audit(engine.AuditInput(structure_path(d), topology_path(d), ph), decisions)
    return _save(d, StoredAudit(input_hash=key, ph=ph, report=report))


def run(d: Path, ph: float) -> AuditResponse:
    """Audit the job's staged structure; decisions already taken on the same input and pH carry over."""
    key = current_hash(d, ph)
    prior = load(d)
    carried = decisions_of(prior.report) if prior and prior.input_hash == key else {}
    _audit(d, key, ph, carried)
    return view(d)


class AuditResponse(BaseModel):
    report: AuditReport
    stale: bool  # the input or pH changed since the report was computed


def _stale(stored: StoredAudit, d: Path, ph: float) -> bool:
    try:
        return stored.input_hash != current_hash(d, ph)
    except MdprepError:
        return True


def _require(d: Path) -> StoredAudit:
    stored = load(d)
    if stored is None:
        raise MdprepError("no_audit", "The job has no audit.", 404)
    return stored


def view(d: Path) -> AuditResponse:
    stored = _require(d)
    return AuditResponse(report=stored.report, stale=_stale(stored, d, stored.ph))


def decide(d: Path, decisions: dict[str, str]) -> AuditResponse:
    """Validation is the engine's: it raises MdprepError("bad_decision", 422) for an unknown fault or option."""
    stored = _require(d)
    _audit(d, stored.input_hash, stored.ph, {**decisions_of(stored.report), **decisions})
    return view(d)


def fresh_report(d: Path, ph: float) -> tuple[AuditReport | None, bool]:
    """(report, False) when the job's stored audit matches its input at `ph`; (None, True) when it is stale; (None, False) without one."""
    stored = load(d)
    if stored is None:
        return None, False
    if _stale(stored, d, ph):
        return None, True
    return stored.report, False


def attach(src: Path, dest: Path) -> None:
    if (src / AUDIT_FILE).is_file():
        shutil.copyfile(src / AUDIT_FILE, dest / AUDIT_FILE)


def decision_at(report: AuditReport | None, code: str, chain: str, lo: float, hi: float) -> str | None:
    """The decision on the `code` fault of `chain` that lists a residue number within lo..hi."""
    for f in report.faults if report else ():
        if f.code == code and f.chain == chain and any(lo <= r <= hi for r in f.residues):
            return f.decision
    return None
