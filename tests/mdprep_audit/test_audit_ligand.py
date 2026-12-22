"""Fault injection for the ligand detectors: each injected fault yields exactly its catalog code."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from backend.mdprep.audit import ligand
from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.audit.engine import AuditInput
from backend.mdprep.audit.schema import Fault

DATA = Path(__file__).parent / "data" / "ligand"


@pytest.fixture
def work(tmp_path: Path) -> Path:
    shutil.copytree(DATA / "ibuprofen", tmp_path / "ibuprofen")
    shutil.copytree(DATA / "erlotinib", tmp_path / "erlotinib")
    return tmp_path / "ibuprofen"


def audit(structure: Path, topology: Path | None) -> list[Fault]:
    inp = AuditInput(structure=structure, ligand_topology=topology)
    return [fault for detector in ligand.DETECTORS for fault in detector(inp)]


def codes(faults: list[Fault]) -> list[str]:
    return sorted(f.code for f in faults)


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def drop_pdb_atoms(path: Path, names: set[str]) -> None:
    lines = path.read_text().splitlines()
    kept = [ln for ln in lines if ln[12:16].strip() not in names]
    path.write_text("\n".join(kept) + "\n")


def drop_mol2_atoms(path: Path, names: set[str]) -> None:
    """Removes atoms and their bonds, renumbers, and moves the removed charge to atom 1."""
    text = path.read_text()
    head, rest = text.split("@<TRIPOS>ATOM")
    atoms_text, rest = rest.split("@<TRIPOS>BOND")
    bonds_text, tail = rest.split("@<TRIPOS>SUBSTRUCTURE")
    atoms = [ln.split() for ln in atoms_text.strip().splitlines()]
    gone = {a[0] for a in atoms if a[1] in names}
    removed = sum(float(a[8]) for a in atoms if a[0] in gone)
    renumber = {a[0]: str(i) for i, a in enumerate((a for a in atoms if a[0] not in gone), 1)}
    kept = [a for a in atoms if a[0] not in gone]
    kept[0][8] = f"{float(kept[0][8]) + removed:.6f}"
    atom_lines = [
        f"{renumber[a[0]]:>7} {a[1]:<8}{a[2]:>10}{a[3]:>10}{a[4]:>10} {a[5]:<6}{a[6]:>4} {a[7]:<4}{a[8]:>10}"
        for a in kept
    ]
    bonds = [ln.split() for ln in bonds_text.strip().splitlines()]
    bond_lines = [
        f"{i:>6}{renumber[b[1]]:>5}{renumber[b[2]]:>5} {b[3]}"
        for i, b in enumerate((b for b in bonds if b[1] not in gone and b[2] not in gone), 1)
    ]
    count = f"{len(kept):>5}{len(bond_lines):>5}"
    head = head.replace(head.splitlines()[2], count + "     1     0     0")
    path.write_text(
        head
        + "@<TRIPOS>ATOM\n"
        + "\n".join(atom_lines)
        + "\n@<TRIPOS>BOND\n"
        + "\n".join(bond_lines)
        + "\n@<TRIPOS>SUBSTRUCTURE"
        + tail
    )


def test_clean_mol2_has_no_faults(work: Path) -> None:
    assert audit(work / "ligand.pdb", work / "LIG.mol2") == []


def test_clean_itp_has_no_faults(work: Path) -> None:
    assert audit(work / "ligand.pdb", work / "LIG.itp") == []


def test_clean_gro_resolves_to_its_itp(work: Path) -> None:
    (work / "LIG.gro").write_text("")
    assert audit(work / "ligand.pdb", work / "LIG.gro") == []


@pytest.mark.parametrize("name", ["anion", "zwit"])
def test_charged_groups_are_not_missing_hydrogens(name: str) -> None:
    assert audit(DATA / name / "ligand.pdb", DATA / name / "LIG.mol2") == []


def test_heavy_atom_structure_is_not_a_name_mismatch(work: Path) -> None:
    drop_pdb_atoms(work / "ligand.pdb", {f"H{i}" for i in range(1, 19)})
    assert codes(audit(work / "ligand.pdb", work / "LIG.mol2")) == ["ligand_bond_order_ambiguous"]


def test_no_topology_and_no_ligand_return_nothing(work: Path) -> None:
    assert audit(work / "ligand.pdb", None) == []
    assert audit(work / "ligand.pdb", work / "absent.itp") == []
    protein_only = work / "protein.pdb"
    protein_only.write_text(
        "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N\nEND\n"
    )
    assert audit(protein_only, work / "LIG.mol2") == []


def test_water_ions_and_additives_are_not_ligands(work: Path) -> None:
    extra = (
        "HETATM  900 NA    NA B 500       9.000   9.000   9.000  1.00 20.00          NA\n"
        "HETATM  901  O   HOH B 501       8.000   8.000   8.000  1.00 20.00           O\n"
    )
    (work / "ligand.pdb").write_text(extra + (work / "ligand.pdb").read_text())
    assert audit(work / "ligand.pdb", work / "LIG.mol2") == []


def test_renamed_atoms_are_a_name_mismatch(work: Path) -> None:
    for old, new in (("C1  ", "CX1 "), ("O1  ", "OX1 "), ("H18 ", "HX8 ")):
        edit(work / "ligand.pdb", f" {old} ", f" {new} ")
    faults = audit(work / "ligand.pdb", work / "LIG.mol2")
    assert codes(faults) == ["ligand_name_mismatch"]
    fault = faults[0]
    assert fault.metrics == {"n_mismatched": 3, "n_atoms": 33}
    assert fault.atoms == ["C1", "O1", "H18"]
    assert fault.id == "ligand_name_mismatch:A:C1"
    assert fault.options == ["rename_from_structure", "acknowledge"]


def test_element_change_under_the_same_name_is_a_name_mismatch(work: Path) -> None:
    edit(work / "ligand.pdb", "20.00           O", "20.00           S")
    faults = audit(work / "ligand.pdb", work / "LIG.mol2")
    assert codes(faults) == ["ligand_name_mismatch"]
    assert faults[0].metrics["n_mismatched"] == 1


def test_dihedral_without_parameters(work: Path) -> None:
    edit(
        work / "LIG.itp",
        "      1      2      4      5     1  0.0000000  0.6508444  3",
        "      1      2      4      5     1",
    )
    faults = audit(work / "ligand.pdb", work / "LIG.itp")
    assert codes(faults) == ["ligand_missing_params"]
    assert faults[0].metrics == {"n_missing_terms": 1, "term_kind": "dihedral"}


def test_improper_without_parameters_is_the_most_frequent_kind(work: Path) -> None:
    edit(
        work / "LIG.itp",
        "      6      8      7     26     4  180.0000771  4.6024000  2",
        "      6      8      7     26     4",
    )
    edit(
        work / "LIG.itp",
        "      8     10      9     27     4  180.0000771  4.6024000  2",
        "      8     10      9     27     4",
    )
    edit(
        work / "LIG.itp",
        "      1      2      4      5     1  0.0000000  0.6508444  3",
        "      1      2      4      5     1",
    )
    faults = audit(work / "ligand.pdb", work / "LIG.itp")
    assert faults[0].metrics == {"n_missing_terms": 3, "term_kind": "improper"}


def test_bond_and_angle_without_parameters(work: Path) -> None:
    bond_line = next(ln for ln in (work / "LIG.itp").read_text().split("[ bonds ]")[1].splitlines()[2:3])
    edit(work / "LIG.itp", bond_line, " ".join(bond_line.split()[:3]))
    faults = audit(work / "ligand.pdb", work / "LIG.itp")
    assert faults[0].metrics == {"n_missing_terms": 1, "term_kind": "bond"}


def test_attn_lines_in_frcmod(work: Path) -> None:
    attn = (
        "c3-ca-ca   0.000   0.000    ATTN, need revision\nc3-c3-ca   0.000   0.000    ATTN, need revision\n"
    )
    edit(work / "LIG.frcmod", "ANGLE\n", "ANGLE\n" + attn)
    faults = audit(work / "ligand.pdb", work / "LIG.mol2")
    assert codes(faults) == ["ligand_missing_params"]
    assert faults[0].metrics == {"n_missing_terms": 2, "term_kind": "angle"}


def test_gaff2_penalty_from_parmchk2_output(work: Path) -> None:
    erlotinib = work.parent / "erlotinib"
    faults = audit(erlotinib / "ligand.pdb", erlotinib / "LIG.mol2")
    assert codes(faults) == ["ligand_high_penalty"]
    assert faults[0].metrics == {"penalty": 97.0, "n_atoms": 52}
    assert faults[0].severity == "warning"


def test_penalty_below_threshold_is_not_flagged(work: Path) -> None:
    edit(work / "LIG.frcmod", "penalty score=  6.0", "penalty score=  9.9")
    assert audit(work / "ligand.pdb", work / "LIG.mol2") == []


def test_cgenff_style_penalty_comment_in_itp(work: Path) -> None:
    edit(work / "LIG.itp", "[ bonds ]", "; PENALTY= 12.5\n[ bonds ]")
    faults = audit(work / "ligand.pdb", work / "LIG.itp")
    assert codes(faults) == ["ligand_high_penalty"]
    assert faults[0].metrics == {"penalty": 12.5, "n_atoms": 33}


def test_noninteger_charge(work: Path) -> None:
    edit(work / "LIG.mol2", "-0.092100", "0.107900")
    faults = audit(work / "ligand.pdb", work / "LIG.mol2")
    assert codes(faults) == ["ligand_charge_noninteger"]
    assert faults[0].metrics == {"net_charge": 0.2}


def test_charge_within_tolerance_is_not_flagged(work: Path) -> None:
    edit(work / "LIG.mol2", "-0.092100", "-0.087100")
    assert audit(work / "ligand.pdb", work / "LIG.mol2") == []


def test_deleted_hydrogens(work: Path) -> None:
    gone = {"H18", "H1", "H2"}
    drop_mol2_atoms(work / "LIG.mol2", gone)
    drop_pdb_atoms(work / "ligand.pdb", gone)
    faults = audit(work / "ligand.pdb", work / "LIG.mol2")
    assert codes(faults) == ["ligand_bond_order_ambiguous", "ligand_hydrogens_missing"]
    missing = next(f for f in faults if f.code == "ligand_hydrogens_missing")
    assert missing.metrics == {"n_expected": 18, "n_found": 15}


def test_heavy_atom_structure_has_ambiguous_bond_orders(work: Path) -> None:
    drop_pdb_atoms(work / "ligand.pdb", {f"H{i}" for i in range(1, 19)})
    faults = audit(work / "ligand.pdb", None)
    assert codes(faults) == ["ligand_bond_order_ambiguous"]
    assert 5 <= faults[0].metrics["n_bonds"] <= 15
    assert faults[0].severity == "warning"


def test_every_fault_carries_exactly_its_catalog_metric_keys(work: Path) -> None:
    drop_pdb_atoms(work / "ligand.pdb", {f"H{i}" for i in range(1, 19)})
    edit(work / "LIG.frcmod", "ANGLE\n", "ANGLE\nc3-ca-ca   0.000   0.000    ATTN, need revision\n")
    edit(work / "LIG.mol2", "-0.092100", "0.107900")
    for fault in audit(work / "ligand.pdb", work / "LIG.mol2"):
        assert set(fault.metrics) == set(CATALOG[fault.code].metrics)
        assert fault.scope == "ligand"
