"""Deterministic parsers for parametrized ligands: GROMACS itp/top and Amber mol2 with its frcmod."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

PENALTY = re.compile(r"penalty(?:\s+score)?\s*=\s*([\d.]+)", re.IGNORECASE)
ELEMENT_MASSES = {
    "B": 10.81,
    "C": 12.011,
    "N": 14.007,
    "O": 15.999,
    "F": 18.998,
    "P": 30.974,
    "S": 32.06,
    "Cl": 35.45,
    "Se": 78.97,
    "Br": 79.904,
    "I": 126.904,
}
HYDROGEN_MASS_MAX = 4.5  # heavy-hydrogen repartitioning
TWO_LETTER_TYPES = {"cl": "Cl", "br": "Br"}
ITP_SECTION_ARITY = {"bonds": 2, "angles": 3, "dihedrals": 4}
FRCMOD_KINDS = {"BOND": "bond", "ANGL": "angle", "DIHE": "dihedral", "IMPR": "improper"}
IMPROPER_FUNCTIONS = {"2", "4"}
SUFFIXES = (".itp", ".top", ".mol2", ".gro")


@dataclass(frozen=True)
class TopologyAtom:
    name: str
    element: str
    charge: float


@dataclass(frozen=True)
class TopologyBond:
    first: int
    second: int
    order: str | None  # mol2 bond type: 1, 2, 3, ar, am


@dataclass(frozen=True)
class Topology:
    atoms: tuple[TopologyAtom, ...]
    bonds: tuple[TopologyBond, ...]
    missing_kinds: tuple[str, ...]  # one entry per bonded term without parameters
    penalties: tuple[float, ...]

    @property
    def net_charge(self) -> float:
        return sum(a.charge for a in self.atoms)


def element_from_mass(mass: float) -> str:
    if mass < HYDROGEN_MASS_MAX:
        return "H"
    return min(ELEMENT_MASSES, key=lambda e: abs(ELEMENT_MASSES[e] - mass))


def element_from_atom_type(atom_type: str) -> str:
    stem = re.split(r"[.\d]", atom_type)[0].lower()
    return TWO_LETTER_TYPES.get(stem[:2], stem[:1].upper())


def _sections(text: str) -> dict[str, list[list[str]]]:
    sections: dict[str, list[list[str]]] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.split(";")[0].strip()
        if line.startswith("["):
            current = line.strip("[] ").lower()
            sections.setdefault(current, [])
        elif line and not line.startswith("#") and current:
            sections[current].append(line.split())
    return sections


def _itp_missing_kinds(sections: dict[str, list[list[str]]]) -> list[str]:
    kinds: list[str] = []
    for name, arity in ITP_SECTION_ARITY.items():
        for fields in sections.get(name, []):
            if len(fields) > arity + 1:
                continue
            if name == "dihedrals":
                kinds.append("improper" if fields[arity] in IMPROPER_FUNCTIONS else "dihedral")
            else:
                kinds.append(name.removesuffix("s"))
    return kinds


def parse_itp(path: Path) -> Topology:
    text = path.read_text()
    sections = _sections(text)
    atoms: list[TopologyAtom] = []
    index: dict[str, int] = {}
    for fields in sections.get("atoms", []):
        index[fields[0]] = len(atoms)
        element = element_from_mass(float(fields[7])) if len(fields) > 7 else ""
        atoms.append(TopologyAtom(fields[4], element, float(fields[6])))
    bonds = tuple(TopologyBond(index[f[0]], index[f[1]], None) for f in sections.get("bonds", []))
    return Topology(
        tuple(atoms),
        bonds,
        tuple(_itp_missing_kinds(sections)),
        tuple(float(p) for p in PENALTY.findall(text)),
    )


def _mol2_block(text: str, tag: str) -> list[list[str]]:
    block = text.split(f"@<TRIPOS>{tag}")[1].split("@<TRIPOS>")[0]
    return [line.split() for line in block.splitlines() if line.strip()]


def parse_mol2(path: Path) -> Topology:
    text = path.read_text()
    atoms = tuple(
        TopologyAtom(f[1], element_from_atom_type(f[5]), float(f[8])) for f in _mol2_block(text, "ATOM")
    )
    bonds = tuple(TopologyBond(int(f[1]) - 1, int(f[2]) - 1, f[3]) for f in _mol2_block(text, "BOND"))
    return Topology(atoms, bonds, (), ())


def parse_frcmod(path: Path) -> tuple[tuple[str, ...], tuple[float, ...]]:
    kinds, kind = [], ""
    text = path.read_text()
    for line in text.splitlines():
        if line.strip().isalpha():
            kind = FRCMOD_KINDS.get(line.strip()[:4], "")
        elif "ATTN" in line and kind:
            kinds.append(kind)
    return tuple(kinds), tuple(float(p) for p in PENALTY.findall(text))


def _with_sibling_params(topology: Topology, frcmod: Path) -> Topology:
    if not frcmod.exists():
        return topology
    kinds, penalties = parse_frcmod(frcmod)
    return Topology(
        topology.atoms,
        topology.bonds,
        topology.missing_kinds + kinds,
        topology.penalties + penalties,
    )


def _with_sibling_orders(topology: Topology, mol2: Path) -> Topology:
    if not mol2.exists():
        return topology
    ordered = parse_mol2(mol2)
    if [a.name for a in ordered.atoms] != [a.name for a in topology.atoms]:
        return topology
    return Topology(topology.atoms, ordered.bonds, topology.missing_kinds, topology.penalties)


def load_topology(path: Path | None) -> Topology | None:
    if path is None or not path.exists() or path.suffix not in SUFFIXES:
        return None
    if path.suffix == ".gro":
        return load_topology(path.with_suffix(".itp"))
    if path.suffix == ".mol2":
        topology = parse_mol2(path)
    else:
        topology = _with_sibling_orders(parse_itp(path), path.with_suffix(".mol2"))
    return _with_sibling_params(topology, path.with_suffix(".frcmod"))


def most_frequent_kind(kinds: tuple[str, ...]) -> str:
    counts = Counter(kinds)
    return max(("bond", "angle", "dihedral", "improper"), key=lambda k: counts[k])
