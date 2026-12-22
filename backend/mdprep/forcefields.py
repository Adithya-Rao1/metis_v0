"""Amber force-field choices for a build: protein, water and ligand sets tied to the leaprc files and solvent box tleap needs."""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_PROTEIN, DEFAULT_WATER, DEFAULT_LIGAND = "ff14SB", "tip3p", "gaff2"
FORMATS = {"gromacs": "GROMACS", "amber": "Amber", "openmm": "OpenMM"}


@dataclass(frozen=True)
class Protein:
    id: str
    label: str
    leaprc: str
    developed_with: tuple[str, ...]  # water models the set was parameterized against


@dataclass(frozen=True)
class Water:
    id: str
    label: str
    leaprc: str
    box: str  # tleap solvent box unit
    sites: int


@dataclass(frozen=True)
class LigandFF:
    id: str
    label: str
    leaprc: str
    atom_type: str  # antechamber -at / parmchk2 -s


PROTEIN = {
    p.id: p
    for p in (
        Protein("ff14SB", "ff14SB", "leaprc.protein.ff14SB", ("tip3p",)),
        Protein("ff19SB", "ff19SB", "leaprc.protein.ff19SB", ("opc",)),
        Protein("ff15ipq", "ff15ipq", "leaprc.protein.ff15ipq", ("spceb",)),
        Protein("fb15", "ff15FB", "leaprc.protein.fb15", ("fb3",)),
        Protein("ff03", "ff03.r1", "leaprc.protein.ff03.r1", ("tip3p",)),
    )
}
WATER = {
    w.id: w
    for w in (
        Water("tip3p", "TIP3P", "leaprc.water.tip3p", "TIP3PBOX", 3),
        Water("opc3", "OPC3", "leaprc.water.opc3", "OPC3BOX", 3),
        Water("spce", "SPC/E", "leaprc.water.spce", "SPCBOX", 3),
        Water("spceb", "SPC/Eb", "leaprc.water.spceb", "SPCBOX", 3),
        Water("fb3", "TIP3P-FB", "leaprc.water.fb3", "FB3BOX", 3),
        Water("tip4pew", "TIP4P-Ew", "leaprc.water.tip4pew", "TIP4PEWBOX", 4),
        Water("opc", "OPC", "leaprc.water.opc", "OPCBOX", 4),
        Water("fb4", "TIP4P-FB", "leaprc.water.fb4", "FB4BOX", 4),
    )
}
LIGAND = {
    f.id: f
    for f in (
        LigandFF("gaff2", "GAFF2", "leaprc.gaff2", "gaff2"),
        LigandFF("gaff", "GAFF", "leaprc.gaff", "gaff"),
    )
}


@dataclass(frozen=True)
class Choice:
    protein: Protein
    water: Water
    ligand: LigandFF

    @property
    def paired(self) -> bool:
        return self.water.id in self.protein.developed_with

    def header(self) -> str:
        return f"source {self.protein.leaprc}\nsource {self.water.leaprc}\nsource {self.ligand.leaprc}\n"


def resolve(protein: str | None = None, water: str | None = None, ligand: str | None = None) -> Choice:
    """The named sets, defaults for None; an unknown name raises ValueError listing the valid ones."""
    for name, table, value in (("protein", PROTEIN, protein), ("water", WATER, water), ("ligand", LIGAND, ligand)):
        if value is not None and value not in table:
            raise ValueError(f"unknown {name} force field {value!r}; choose from {', '.join(table)}")
    return Choice(
        PROTEIN[protein or DEFAULT_PROTEIN], WATER[water or DEFAULT_WATER], LIGAND[ligand or DEFAULT_LIGAND]
    )


def catalog() -> dict:
    """What the web form offers: ids, labels, water sites and which water each protein set was developed with."""
    return {
        "protein": [{"id": p.id, "label": p.label, "developed_with": list(p.developed_with)} for p in PROTEIN.values()],
        "water": [{"id": w.id, "label": w.label, "sites": w.sites} for w in WATER.values()],
        "ligand": [{"id": f.id, "label": f.label} for f in LIGAND.values()],
        "formats": [{"id": i, "label": label} for i, label in FORMATS.items()],
        "default": {"protein": DEFAULT_PROTEIN, "water": DEFAULT_WATER, "ligand": DEFAULT_LIGAND},
    }
