"""Ligand groups of a PDB or mmCIF structure: HETATM residues that are not water, ions, metals or additives."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import gemmi

from backend.mdprep.inspect import ADDITIVES, IONS, METALS, WATER

MIN_HEAVY_ATOMS = 5
ALTLOCS = ("\0", "A")


@dataclass(frozen=True)
class StructureAtom:
    name: str
    element: str
    position: tuple[float, float, float]


@dataclass(frozen=True)
class StructureLigand:
    chain: str
    resname: str
    seqid: int
    atoms: tuple[StructureAtom, ...]

    @property
    def label(self) -> str:
        return self.chain or self.resname

    @property
    def has_hydrogens(self) -> bool:
        return any(a.element == "H" for a in self.atoms)


def _is_ligand(residue: gemmi.Residue) -> bool:
    name = residue.name.upper()
    excluded = WATER | IONS | METALS | ADDITIVES
    heavy = sum(1 for a in residue if a.element.name != "H")
    return (
        residue.het_flag == "H"
        and residue.entity_type != gemmi.EntityType.Polymer
        and name not in excluded
        and heavy >= MIN_HEAVY_ATOMS
    )


def _atoms(residue: gemmi.Residue) -> tuple[StructureAtom, ...]:
    return tuple(
        StructureAtom(a.name, a.element.name, (a.pos.x, a.pos.y, a.pos.z))
        for a in residue
        if a.altloc in ALTLOCS
    )


def read_ligands(structure: Path) -> list[StructureLigand]:
    st = gemmi.read_structure(str(structure))
    st.setup_entities()
    return [
        StructureLigand(chain.name, r.name, r.seqid.num or 0, _atoms(r))
        for chain in st[0]
        for r in chain
        if _is_ligand(r)
    ]
