"""Runs every detector, fails closed: a crashed detector, an unknown fault, or an undecided fault keeps the gate closed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from backend.mdprep.audit import ligand, protein
from backend.mdprep.audit.schema import AuditReport, ChainStrip, Fault


@dataclass(frozen=True)
class AuditInput:
    structure: Path  # PDB or mmCIF as uploaded or fetched
    ligand_topology: Path | None = None  # parametrized ligand (itp/mol2/gro) when one exists
    ph: float = 7.0


Detector = Callable[[AuditInput], list[Fault]]
DETECTORS: tuple[Detector, ...] = (*protein.DETECTORS, *ligand.DETECTORS)


def build_strips(inp: AuditInput) -> list[ChainStrip]:
    return protein.strips(inp)


def run_audit(inp: AuditInput, decisions: dict[str, str] | None = None) -> AuditReport:
    raise NotImplementedError
