from audit_inject import DETECTABLE, INJECTORS

from backend.mdprep.audit import ligand, protein
from backend.mdprep.audit.catalog import CATALOG


def test_every_catalog_code_has_a_detector():
    owned = set(protein.DETECTOR_BY_CODE) | {c for c in CATALOG if c.startswith("ligand_")}
    assert owned == set(CATALOG)


def test_protein_detectors_are_one_per_code():
    assert len(protein.DETECTORS) == len(protein.DETECTOR_BY_CODE)
    assert all(not c.startswith("ligand_") for c in protein.DETECTOR_BY_CODE)


def test_every_non_ligand_code_is_covered_by_injection_tests():
    assert set(DETECTABLE) == set(protein.DETECTOR_BY_CODE)
    assert set(INJECTORS) | {"ambiguous_protonation"} == set(DETECTABLE)


def test_ligand_detectors_do_not_claim_protein_codes():
    assert all(not name.startswith(("chain_", "metal_")) for name in (d.__name__ for d in ligand.DETECTORS))
