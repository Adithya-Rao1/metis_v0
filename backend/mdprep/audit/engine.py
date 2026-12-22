"""Runs every detector, fails closed: a crashed detector, an unknown fault, or an undecided fault keeps the gate closed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from backend.mdprep.audit import ligand, protein
from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.audit.schema import AuditReport, ChainStrip, Counts, Fault
from backend.mdprep.errors import MdprepError

SEVERITY_RANK = {"blocker": 0, "warning": 1, "info": 2}
ACKNOWLEDGE = "acknowledge"


@dataclass(frozen=True)
class AuditInput:
    structure: Path  # PDB or mmCIF as uploaded or fetched
    ligand_topology: Path | None = None  # parametrized ligand (itp/mol2/gro) when one exists
    ph: float = 7.0


Detector = Callable[[AuditInput], list[Fault]]
DETECTORS: tuple[Detector, ...] = (*protein.DETECTORS, *ligand.DETECTORS)


def build_strips(inp: AuditInput) -> list[ChainStrip]:
    return protein.strips(inp)


def _unclassified(name: str) -> Fault:
    return Fault(
        id=f"unclassified::{name}",
        code="unclassified",
        severity="blocker",
        scope="system",
        metrics={"detector": name},
    )


def _run_detector(detector: Detector, inp: AuditInput) -> list[Fault]:
    found = detector(inp)
    if any(f.code not in CATALOG for f in found):
        raise ValueError(detector.__name__)
    return found


def _collect(inp: AuditInput) -> tuple[list[Fault], int]:
    faults: list[Fault] = []
    checks_run = 0
    for detector in DETECTORS:
        try:
            faults += _run_detector(detector, inp)
            checks_run += 1
        except Exception:
            faults.append(_unclassified(detector.__name__))
    return faults, checks_run


def _strips(inp: AuditInput, faults: list[Fault]) -> list[ChainStrip]:
    try:
        return build_strips(inp)
    except Exception:
        faults.append(_unclassified("strips"))
        return []


def _finalize_options(fault: Fault) -> None:
    extra = [] if fault.code == "unclassified" else fault.options
    fault.options = list(dict.fromkeys([*extra, ACKNOWLEDGE]))


def _apply_decisions(faults: list[Fault], decisions: dict[str, str]) -> None:
    by_id = {f.id: f for f in faults}
    for fault_id, option in decisions.items():
        fault = by_id.get(fault_id)
        if fault is None or option not in fault.options:
            raise MdprepError("bad_decision", "Decision does not match a fault or one of its options.", 422)
        fault.decision = option


def _sort_key(fault: Fault) -> tuple[int, str, int, str]:
    return (
        SEVERITY_RANK[fault.severity],
        fault.chain or "",
        fault.residues[0] if fault.residues else 0,
        fault.id,
    )


def _counts(faults: list[Fault]) -> Counts:
    counts = Counts()
    for f in faults:
        setattr(counts, f.severity, getattr(counts, f.severity) + 1)
        if f.severity != "info" and f.decision is None:
            counts.undecided += 1
    return counts


def run_audit(inp: AuditInput, decisions: dict[str, str] | None = None) -> AuditReport:
    faults, checks_run = _collect(inp)
    strips = _strips(inp, faults)
    for fault in faults:
        _finalize_options(fault)
    _apply_decisions(faults, decisions or {})
    faults.sort(key=_sort_key)
    counts = _counts(faults)
    closed = counts.undecided or checks_run != len(CATALOG) or any(f.code == "unclassified" for f in faults)
    return AuditReport(
        structure_id=inp.structure.stem,
        checks_run=checks_run,
        checks_total=len(CATALOG),
        counts=counts,
        gate="closed" if closed else "open",
        faults=faults,
        strips=sorted(strips, key=lambda s: s.chain),
    )
