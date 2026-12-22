"""Wire format of the audit report. Metrics are numbers or short codes, never sentences."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["blocker", "warning", "info"]
Scope = Literal["protein", "ligand", "system"]
ResidueState = Literal["ok", "missing", "altloc", "partial_occupancy", "nonstandard", "clash"]
Metric = int | float | str


class Fault(BaseModel):
    id: str  # stable within one audit: "<code>:<chain>:<first residue or atom>"
    code: str  # a key of catalog.CATALOG, or "unclassified"
    severity: Severity
    scope: Scope
    chain: str | None = None
    residues: list[int] = Field(default_factory=list)  # author residue numbers
    atoms: list[str] = Field(default_factory=list)  # atom names, for ligand faults
    names: list[str] = Field(default_factory=list)  # residue or hetero names
    metrics: dict[str, Metric] = Field(default_factory=dict)  # keys come from the catalog entry
    options: list[str] = Field(
        default_factory=list
    )  # decisions the user may take; always includes "acknowledge"
    decision: str | None = None


class ResidueCell(BaseModel):
    number: int
    name: str
    state: ResidueState


class ChainStrip(BaseModel):
    chain: str
    first: int
    last: int
    cells: list[ResidueCell]  # one per residue slot in first..last, missing ones included


class Counts(BaseModel):
    blocker: int = 0
    warning: int = 0
    info: int = 0
    undecided: int = 0  # blockers and warnings without a decision


class AuditReport(BaseModel):
    structure_id: str
    checks_run: int
    checks_total: (
        int  # len(catalog.CATALOG); a smaller checks_run means a detector crashed and the gate stays closed
    )
    counts: Counts
    gate: Literal["open", "closed"]
    faults: list[Fault]
    strips: list[ChainStrip]
