"""Real PDB slices: 1CA2 (chain break, zinc), 4INS (altlocs, zinc, declared disulfides), 1M17 (zero occupancy)."""

from __future__ import annotations

from audit_inject import DATA

from backend.mdprep.audit import engine
from backend.mdprep.audit.engine import AuditInput


def audit(name: str):
    return engine.run_audit(AuditInput(DATA / name))


def codes(report) -> set[str]:
    return {f.code for f in report.faults}


def test_carbonic_anhydrase_slice_reports_break_and_zinc():
    report = audit("ca2_gap_zn.pdb")
    (gap,) = [f for f in report.faults if f.code == "chain_gap"]
    assert (gap.chain, gap.residues, gap.metrics["gap_length"]) == ("A", [125, 126, 127], 1)
    (zinc,) = [f for f in report.faults if f.code == "metal_site"]
    assert zinc.metrics["n_metals"] == 1
    assert zinc.metrics["min_coord_distance_a"] < 2.3


def test_insulin_slice_reports_altlocs_and_zinc_but_not_declared_disulfides():
    report = audit("insulin_altloc_zn.pdb")
    assert {"altloc", "metal_site"} <= codes(report)
    assert "disulfide_geometry" not in codes(report)
    assert all(f.metrics["n_locations"] >= 2 for f in report.faults if f.code == "altloc")


def test_real_zero_occupancy_atoms_are_a_blocker(tmp_path):
    lines = (DATA / "egfr_clean.pdb").read_text().splitlines()
    patched = [
        line[:54] + "  0.00" + line[60:] if line.startswith("ATOM") and line[22:26].strip() == "725" else line
        for line in lines
    ]
    path = tmp_path / "zero.pdb"
    path.write_text("\n".join(patched) + "\n")
    report = engine.run_audit(AuditInput(path))
    (fault,) = [f for f in report.faults if f.code == "zero_occupancy"]
    assert fault.severity == "blocker" and fault.residues == [725]
