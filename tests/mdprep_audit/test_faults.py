"""Fault injection: each injected defect yields exactly its catalog code, with metrics in range."""

from __future__ import annotations

import pytest
from audit_inject import INJECTORS, first_of

from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.audit.schema import AuditReport, Fault


def new_faults(report: AuditReport, clean: AuditReport) -> list[Fault]:
    known = {f.id for f in clean.faults}
    return [f for f in report.faults if f.id not in known]


def protonation_count(report: AuditReport) -> int:
    return sum(f.code == "ambiguous_protonation" for f in report.faults)


def injected(clean_structure, audit_injected, clean_report, code: str) -> list[Fault]:
    INJECTORS[code](clean_structure)
    found = new_faults(audit_injected(clean_structure), clean_report)
    assert {f.code for f in found} == {code}
    return found


def test_clean_structure_has_no_blocker(clean_report):
    assert clean_report.counts.blocker == 0
    assert not {f.code for f in clean_report.faults} & {"chain_gap", "steric_clash", "nonstandard_residue"}


@pytest.mark.parametrize("code", sorted(INJECTORS))
def test_injected_fault_is_reported_with_catalog_shape(clean_structure, audit_injected, clean_report, code):
    for fault in injected(clean_structure, audit_injected, clean_report, code):
        entry = CATALOG[code]
        assert fault.severity == entry.severity
        assert fault.scope == entry.scope
        assert set(fault.metrics) <= set(entry.metrics)
        assert fault.options == [*entry.options, "acknowledge"]
        assert fault.id == f"{code}:{fault.chain}:{fault.residues[0]}"
        assert fault.decision is None


def test_chain_gap_spans_the_break(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "chain_gap")
    assert fault.chain == "A"
    assert fault.residues == [759, 760, 761, 762, 763, 764]
    assert fault.id == "chain_gap:A:759"
    assert fault.metrics["gap_length"] == 4
    assert 0 < fault.metrics["dist_to_ligand_a"] < 60


def test_terminus_truncated_lists_missing_end_residues(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "terminus_truncated")
    assert fault.chain == "A"
    assert fault.residues[0] == 857
    assert fault.metrics["missing_residues"] == len(fault.residues)
    assert fault.id == f"terminus_truncated:A:{fault.residues[0]}"


def test_clean_termini_list_residues_beyond_the_modeled_ends(clean_report):
    ends = {f.residues[0]: f for f in clean_report.faults if f.code == "terminus_truncated"}
    assert min(ends) < 700 and max(ends) > 860
    assert all(f.chain == "A" for f in ends.values())


def test_missing_atoms_counts_removed_atom(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "missing_atoms")
    assert fault.metrics == {"atoms_missing": 1}
    assert fault.atoms == ["NZ"]
    assert fault.names == ["LYS"]


def test_altloc_metrics(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "altloc")
    assert fault.metrics == {"n_locations": 2, "max_occupancy": 0.6}
    assert fault.residues == [740]
    assert fault.names == ["TYR"]


def test_partial_occupancy_metric(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "partial_occupancy")
    assert fault.metrics == {"occupancy": 0.5}


def test_zero_occupancy_is_a_blocker(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "zero_occupancy")
    assert fault.severity == "blocker"
    assert fault.metrics == {"atoms_zero_occ": 3}


def test_unknown_residue_name_surfaces_as_nonstandard(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "nonstandard_residue")
    assert fault.metrics == {"count": 1}
    assert fault.residues == [745]
    assert fault.names == ["ZZZ"]


def test_unknown_hetero_group(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "unmodeled_hetero")
    assert fault.metrics == {"count": 1}
    assert fault.residues == [2001]
    assert fault.names == ["QQQ"]


def test_zinc_site_reports_coordination_distance(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "metal_site")
    assert fault.metrics["n_metals"] == 1
    assert fault.names == ["ZN"]
    assert 2.0 <= fault.metrics["min_coord_distance_a"] <= 2.2


def test_clash_reports_minimum_distance(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "steric_clash")
    assert fault.metrics["min_distance_a"] <= 1.0
    assert fault.metrics["n_pairs"] >= 1
    assert {710, 810} <= set(fault.residues)


def test_close_cysteines_report_distance(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "disulfide_geometry")
    assert fault.metrics == {"ss_distance_a": 2.05}
    assert fault.names == ["CYS"]
    assert len(fault.residues) == 2


def test_duplicate_residue_number(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "duplicate_residue_id")
    assert fault.metrics == {"count": 2}
    assert fault.residues == [720]


def test_insertion_code(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "insertion_code")
    assert fault.metrics == {"count": 1}
    assert fault.residues == [750]


def test_unknown_element(clean_structure, audit_injected, clean_report):
    (fault,) = injected(clean_structure, audit_injected, clean_report, "unknown_element")
    assert fault.metrics == {"count": 1}
    assert fault.atoms == ["CA"]


def test_histidines_are_ambiguous_at_neutral_ph(clean_report):
    faults = [f for f in clean_report.faults if f.code == "ambiguous_protonation"]
    assert faults
    assert all(f.metrics == {"pka": 6.5, "ph": 7.0, "delta_to_default": -0.5} for f in faults)
    assert all(f.names == ["HIS"] for f in faults)


def test_named_histidine_state_is_not_ambiguous(clean_structure, audit_injected, clean_report):
    first_of(clean_structure, "HIS").name = "HIE"
    report = audit_injected(clean_structure)
    assert protonation_count(report) == protonation_count(clean_report) - 1


def test_cysteine_is_ambiguous_near_its_pka(clean_structure, audit_injected):
    report = audit_injected(clean_structure, ph=8.3)
    cys = [f for f in report.faults if f.code == "ambiguous_protonation"]
    assert cys
    assert all(f.metrics == {"pka": 8.3, "ph": 8.3, "delta_to_default": 0.0} for f in cys)
