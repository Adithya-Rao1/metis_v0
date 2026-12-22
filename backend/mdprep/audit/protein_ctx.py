"""Shared structure context, residue classification and fault construction for the protein detectors."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING

import gemmi

from backend.mdprep import inspect as inspector
from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.audit.schema import Fault, Metric

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput

SIDE_CHAINS = {
    "ALA": "CB",
    "ARG": "CB CG CD NE CZ NH1 NH2",
    "ASN": "CB CG OD1 ND2",
    "ASP": "CB CG OD1 OD2",
    "CYS": "CB SG",
    "GLN": "CB CG CD OE1 NE2",
    "GLU": "CB CG CD OE1 OE2",
    "GLY": "",
    "HIS": "CB CG ND1 CD2 CE1 NE2",
    "ILE": "CB CG1 CG2 CD1",
    "LEU": "CB CG CD1 CD2",
    "LYS": "CB CG CD CE NZ",
    "MET": "CB CG SD CE",
    "PHE": "CB CG CD1 CD2 CE1 CE2 CZ",
    "PRO": "CB CG CD",
    "SER": "CB OG",
    "THR": "CB OG1 CG2",
    "TRP": "CB CG CD1 CD2 NE1 CE2 CE3 CZ2 CZ3 CH2",
    "TYR": "CB CG CD1 CD2 CE1 CE2 CZ OH",
    "VAL": "CB CG1 CG2",
}
BACKBONE = ("N", "CA", "C", "O")
PARENT = {
    "HID": "HIS",
    "HIE": "HIS",
    "HIP": "HIS",
    "CYX": "CYS",
    "CYM": "CYS",
    "ASH": "ASP",
    "GLH": "GLU",
    "LYN": "LYS",
}
STANDARD = frozenset(SIDE_CHAINS) | frozenset(PARENT)
NO_ALTLOC = "\0"
MIN_LIGAND_HEAVY = 5


@dataclass
class Ctx:
    st: gemmi.Structure  # altlocs kept, hydrogens removed
    report: inspector.Report  # inspector view with the first altloc only
    ph: float

    @cached_property
    def ns(self) -> gemmi.NeighborSearch:
        return gemmi.NeighborSearch(self.st[0], self.st.cell, 5).populate()

    @cached_property
    def ligand_sites(self) -> frozenset[tuple[str, int]]:
        return frozenset((site.chain, site.seqid) for site in self.report.ligands)

    @cached_property
    def ligand_atoms(self) -> list[gemmi.Position]:
        return [a.pos for chain, res in residues(self.st) if self.is_ligand(chain, res) for a in res]

    def is_ligand(self, chain: str, res: gemmi.Residue) -> bool:
        return res.het_flag == "H" and (chain, number(res)) in self.ligand_sites

    def atoms_of(self, chain: str, numbers: Iterable[int]) -> list[gemmi.Position]:
        wanted = set(numbers)
        return [a.pos for ch, res in residues(self.st) if ch == chain and number(res) in wanted for a in res]

    def ligand_metric(self, positions: Iterable[gemmi.Position]) -> dict[str, Metric]:
        ligand = self.ligand_atoms
        if not ligand:
            return {}
        return {"dist_to_ligand_a": round(min(p.dist(q) for p in positions for q in ligand), 2)}


@lru_cache(maxsize=4)
def _load(path: str, mtime_ns: int, size: int, ph: float) -> Ctx:
    st = gemmi.read_structure(path)
    st.setup_entities()
    st.assign_label_seq_id()
    st.remove_hydrogens()
    return Ctx(st, inspector.inspect(inspector.load(path)), ph)


def context(inp: AuditInput) -> Ctx:
    stat = inp.structure.stat()
    return _load(str(inp.structure), stat.st_mtime_ns, stat.st_size, inp.ph)


def residues(st: gemmi.Structure) -> Iterator[tuple[str, gemmi.Residue]]:
    for chain in st[0]:
        for res in chain:
            yield chain.name, res


def number(res: gemmi.Residue | gemmi.ResidueId) -> int:
    return int(res.seqid.num or 0)


def is_water(res: gemmi.Residue) -> bool:
    return res.name in inspector.WATER


def is_chain_member(res: gemmi.Residue) -> bool:
    if is_water(res):
        return False
    info = gemmi.find_tabulated_residue(res.name)
    return res.het_flag == "A" or (info is not None and info.is_amino_acid())


def parent_name(name: str) -> str:
    return PARENT.get(name, name)


def make_fault(
    code: str,
    chain: str,
    residues_: list[int],
    metrics: dict[str, Metric],
    atoms: Iterable[str] = (),
    names: Iterable[str] = (),
) -> Fault:
    entry = CATALOG[code]
    if not set(metrics) <= set(entry.metrics):
        raise ValueError(code)
    return Fault(
        id=f"{code}:{chain}:{residues_[0]}",
        code=code,
        severity=entry.severity,
        scope=entry.scope,
        chain=chain,
        residues=residues_,
        atoms=list(atoms),
        names=sorted(set(names)),
        metrics=metrics,
        options=list(entry.options),
    )
