"""Fault injectors: each edits a gemmi model of the clean structure so exactly one catalog code appears."""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path

import gemmi

DATA = Path(__file__).parent / "data"


DETECTABLE = (
    "chain_gap",
    "terminus_truncated",
    "missing_atoms",
    "altloc",
    "partial_occupancy",
    "zero_occupancy",
    "nonstandard_residue",
    "unmodeled_hetero",
    "metal_site",
    "steric_clash",
    "ambiguous_protonation",
    "disulfide_geometry",
    "duplicate_residue_id",
    "insertion_code",
    "unknown_element",
)


def chain(st: gemmi.Structure) -> gemmi.Chain:
    return st[0]["A"]


def residue(st: gemmi.Structure, number: int) -> gemmi.Residue:
    return next(r for r in chain(st) if r.seqid.num == number)


def first_of(st: gemmi.Structure, name: str, n: int = 0) -> gemmi.Residue:
    return [r for r in chain(st) if r.name == name][n]


def delete_run(st: gemmi.Structure, first: int, last: int) -> None:
    ch = chain(st)
    for i in reversed(range(len(ch))):
        if first <= ch[i].seqid.num <= last and ch[i].het_flag == "A":
            del ch[i]


def gap(st: gemmi.Structure) -> None:
    delete_run(st, 760, 763)


def truncate_c_terminus(st: gemmi.Structure) -> None:
    delete_run(st, 857, 860)


def drop_side_chain_atom(st: gemmi.Structure) -> None:
    res = first_of(st, "LYS")
    res.remove_atom("NZ", "*")


def add_altloc(st: gemmi.Structure) -> None:
    res = residue(st, 740)
    others = []
    for atom in res:
        other = atom.clone()
        atom.altloc, atom.occ = "A", 0.6
        other.altloc, other.occ = "B", 0.4
        others.append(other)
    for other in others:
        res.add_atom(other)


def set_occupancy(st: gemmi.Structure, number: int, occ: float, n_atoms: int | None = None) -> None:
    for atom in list(residue(st, number))[:n_atoms]:
        atom.occ = occ


def partial(st: gemmi.Structure) -> None:
    set_occupancy(st, 745, 0.5)


def zero(st: gemmi.Structure) -> None:
    set_occupancy(st, 745, 0.0, 3)


def rename_unknown(st: gemmi.Structure) -> None:
    residue(st, 745).name = "ZZZ"


def _het(name: str, number: int, atoms: list[tuple[str, str, gemmi.Position]]) -> gemmi.Residue:
    res = gemmi.Residue()
    res.name, res.het_flag = name, "H"
    res.seqid = gemmi.SeqId(number, " ")
    for atom_name, element, pos in atoms:
        atom = gemmi.Atom()
        atom.name, atom.element, atom.pos, atom.occ = atom_name, gemmi.Element(element), pos, 1.0
        res.add_atom(atom)
    return res


def add_unknown_hetero(st: gemmi.Structure) -> None:
    origin = gemmi.Position(60, 60, 60)
    atoms = [
        ("C1", "C", origin),
        ("C2", "C", origin + gemmi.Position(1.5, 0, 0)),
        ("O1", "O", origin + gemmi.Position(3, 0, 0)),
    ]
    chain(st).add_residue(_het("QQQ", 2001, atoms))


def add_zinc(st: gemmi.Structure) -> None:
    his = first_of(st, "HIS")
    ne2, cd2 = his["NE2"][0].pos, his["CD2"][0].pos
    offset = (ne2 - cd2).normalized() * 2.1
    chain(st).add_residue(_het("ZN", 2002, [("ZN", "Zn", ne2 + gemmi.Position(offset))]))


def clash(st: gemmi.Structure) -> None:
    a = residue(st, 710)["CA"][0]
    residue(st, 810)["CA"][0].pos = a.pos + gemmi.Position(1.0, 0, 0)


def duplicate_id(st: gemmi.Structure) -> None:
    dup = copy.copy(residue(st, 720))
    for atom in dup:
        atom.pos = atom.pos + gemmi.Position(40, 40, 40)
    chain(st).add_residue(dup)


def add_insertion_code(st: gemmi.Structure) -> None:
    residue(st, 750).seqid = gemmi.SeqId(750, "A")


def unknown_element(st: gemmi.Structure) -> None:
    residue(st, 745)["CA"][0].element = gemmi.Element("X")


def _cysteines(st: gemmi.Structure) -> tuple[gemmi.Residue, gemmi.Residue]:
    return first_of(st, "CYS", 0), first_of(st, "CYS", 1)


def close_cysteines(st: gemmi.Structure) -> None:
    first, second = _cysteines(st)
    sg, cb = first["SG"][0].pos, first["CB"][0].pos
    second["SG"][0].pos = sg + gemmi.Position((sg - cb).normalized() * 2.05)


INJECTORS: dict[str, Callable[[gemmi.Structure], None]] = {
    "chain_gap": gap,
    "terminus_truncated": truncate_c_terminus,
    "missing_atoms": drop_side_chain_atom,
    "altloc": add_altloc,
    "partial_occupancy": partial,
    "zero_occupancy": zero,
    "nonstandard_residue": rename_unknown,
    "unmodeled_hetero": add_unknown_hetero,
    "metal_site": add_zinc,
    "steric_clash": clash,
    "disulfide_geometry": close_cysteines,
    "duplicate_residue_id": duplicate_id,
    "insertion_code": add_insertion_code,
    "unknown_element": unknown_element,
}
