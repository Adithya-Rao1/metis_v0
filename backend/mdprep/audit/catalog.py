"""Every fault the audit can report. A detector exists and is tested for each entry (tests/mdprep_audit/test_catalog.py)."""

from __future__ import annotations

from dataclasses import dataclass

from backend.mdprep.audit.schema import Scope, Severity


@dataclass(frozen=True)
class Entry:
    code: str
    severity: Severity
    scope: Scope
    metrics: tuple[str, ...]  # metric keys a Fault of this code carries
    options: tuple[str, ...]  # decisions offered besides "acknowledge"


_ENTRIES = (
    Entry("chain_gap", "blocker", "protein", ("gap_length", "dist_to_ligand_a"), ("cap", "model_loop")),
    Entry(
        "terminus_truncated",
        "warning",
        "protein",
        ("missing_residues", "dist_to_ligand_a"),
        ("cap", "keep_native"),
    ),
    Entry("missing_atoms", "warning", "protein", ("atoms_missing",), ("rebuild", "remove_residue")),
    Entry(
        "altloc", "warning", "protein", ("n_locations", "max_occupancy"), ("keep_highest", "choose_location")
    ),
    Entry("partial_occupancy", "warning", "protein", ("occupancy",), ("keep",)),
    Entry("zero_occupancy", "blocker", "protein", ("atoms_zero_occ",), ("remove", "keep")),
    Entry("nonstandard_residue", "blocker", "protein", ("count",), ("map_to_parent", "remove")),
    Entry("unmodeled_hetero", "blocker", "system", ("count",), ("remove", "parametrize")),
    Entry("metal_site", "blocker", "system", ("n_metals", "min_coord_distance_a"), ("remove", "keep_bonded")),
    Entry("steric_clash", "warning", "protein", ("min_distance_a", "n_pairs"), ("keep", "minimize_first")),
    Entry(
        "ambiguous_protonation",
        "warning",
        "protein",
        ("pka", "ph", "delta_to_default"),
        ("hid", "hie", "hip", "default"),
    ),
    Entry("disulfide_geometry", "warning", "protein", ("ss_distance_a",), ("bond", "no_bond")),
    Entry("duplicate_residue_id", "blocker", "protein", ("count",), ()),
    Entry("insertion_code", "warning", "protein", ("count",), ("renumber",)),
    Entry("unknown_element", "blocker", "system", ("count",), ()),
    Entry(
        "ligand_name_mismatch", "blocker", "ligand", ("n_mismatched", "n_atoms"), ("rename_from_structure",)
    ),
    Entry("ligand_missing_params", "blocker", "ligand", ("n_missing_terms", "term_kind"), ("reparametrize",)),
    Entry("ligand_high_penalty", "warning", "ligand", ("penalty", "n_atoms"), ("reparametrize", "keep")),
    Entry("ligand_charge_noninteger", "blocker", "ligand", ("net_charge",), ("round", "reparametrize")),
    Entry("ligand_hydrogens_missing", "blocker", "ligand", ("n_expected", "n_found"), ("add_hydrogens",)),
    Entry("ligand_bond_order_ambiguous", "warning", "ligand", ("n_bonds",), ("from_smiles", "keep")),
)

CATALOG: dict[str, Entry] = {e.code: e for e in _ENTRIES}
