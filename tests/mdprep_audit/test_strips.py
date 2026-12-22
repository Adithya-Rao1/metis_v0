from __future__ import annotations

from audit_inject import INJECTORS, add_altloc, clash
from conftest import DATA

from backend.mdprep.audit.engine import AuditInput, build_strips


def states(strips, chain="A"):
    return {c.number: c.state for s in strips if s.chain == chain for c in s.cells}


def test_clean_strip_covers_every_slot_without_missing():
    (strip,) = build_strips(AuditInput(DATA / "egfr_clean.pdb"))
    assert (strip.chain, strip.first, strip.last) == ("A", 700, 860)
    assert [c.number for c in strip.cells] == list(range(700, 861))
    assert "missing" not in {c.state for c in strip.cells}


def test_gap_slots_are_listed_as_missing(clean_structure, audit_injected, tmp_path):
    INJECTORS["chain_gap"](clean_structure)
    path = tmp_path / "gap.pdb"
    clean_structure.write_pdb(str(path))
    got = states(build_strips(AuditInput(path)))
    assert [got[n] for n in range(760, 764)] == ["missing"] * 4
    assert [c.name for s in build_strips(AuditInput(path)) for c in s.cells if c.state == "missing"] != [
        ""
    ] * 4


def test_worst_state_wins(clean_structure, tmp_path):
    add_altloc(clean_structure)
    clash(clean_structure)
    path = tmp_path / "mixed.pdb"
    clean_structure.write_pdb(str(path))
    got = states(build_strips(AuditInput(path)))
    assert got[740] == "altloc"
    assert got[710] == got[810] == "clash"
