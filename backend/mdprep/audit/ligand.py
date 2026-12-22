"""Ligand and parameter detectors. Each returns Fault objects for the catalog codes it owns."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.audit.ligand_chem import ambiguous_bonds, hydrogen_counts
from backend.mdprep.audit.ligand_structure import StructureLigand, read_ligands
from backend.mdprep.audit.ligand_topology import (
    Topology,
    load_topology,
    most_frequent_kind,
)
from backend.mdprep.audit.schema import Fault, Metric

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput, Detector

PENALTY_WARN = 10.0
CHARGE_TOLERANCE = 0.01


def _fault(
    code: str, ligand: StructureLigand, first_atom: str, atoms: list[str], metrics: Mapping[str, Metric]
) -> Fault:
    entry = CATALOG[code]
    return Fault(
        id=f"{code}:{ligand.label}:{first_atom}",
        code=code,
        severity=entry.severity,
        scope=entry.scope,
        chain=ligand.chain or None,
        residues=[ligand.seqid],
        atoms=atoms,
        metrics=dict(metrics),
        options=[*entry.options, "acknowledge"],
    )


def _target(inp: AuditInput) -> tuple[StructureLigand, Topology] | None:
    topology = load_topology(inp.ligand_topology)
    ligands = read_ligands(inp.structure)
    if topology is None or not ligands:
        return None
    names = {a.name for a in topology.atoms}
    best = max(ligands, key=lambda lig: len(names & {a.name for a in lig.atoms}))
    return best, topology


def _first_copies(ligands: list[StructureLigand]) -> list[StructureLigand]:
    first: dict[str, StructureLigand] = {}
    for ligand in ligands:
        first.setdefault(ligand.resname, ligand)
    return list(first.values())


def name_mismatch(inp: AuditInput) -> list[Fault]:
    target = _target(inp)
    if target is None:
        return []
    ligand, topology = target
    in_structure = {a.name: a.element for a in ligand.atoms}
    compared = [a for a in topology.atoms if ligand.has_hydrogens or a.element != "H"]
    in_topology = {a.name for a in compared}
    from_topology = [
        a.name
        for a in compared
        if a.name not in in_structure or (a.element and a.element != in_structure[a.name])
    ]
    from_structure = [a.name for a in ligand.atoms if a.name not in in_topology]
    unmatched = from_topology or from_structure
    if not unmatched:
        return []
    metrics = {"n_mismatched": max(len(from_topology), len(from_structure)), "n_atoms": len(compared)}
    return [_fault("ligand_name_mismatch", ligand, unmatched[0], unmatched, metrics)]


def missing_params(inp: AuditInput) -> list[Fault]:
    target = _target(inp)
    if target is None or not target[1].missing_kinds:
        return []
    ligand, topology = target
    metrics: dict[str, Metric] = {
        "n_missing_terms": len(topology.missing_kinds),
        "term_kind": most_frequent_kind(topology.missing_kinds),
    }
    return [_fault("ligand_missing_params", ligand, topology.atoms[0].name, [], metrics)]


def high_penalty(inp: AuditInput) -> list[Fault]:
    target = _target(inp)
    if target is None or not target[1].penalties or max(target[1].penalties) < PENALTY_WARN:
        return []
    ligand, topology = target
    metrics = {"penalty": max(topology.penalties), "n_atoms": len(topology.atoms)}
    return [_fault("ligand_high_penalty", ligand, topology.atoms[0].name, [], metrics)]


def charge_noninteger(inp: AuditInput) -> list[Fault]:
    target = _target(inp)
    if target is None or abs(target[1].net_charge - round(target[1].net_charge)) <= CHARGE_TOLERANCE:
        return []
    ligand, topology = target
    metrics = {"net_charge": round(topology.net_charge, 4)}
    return [_fault("ligand_charge_noninteger", ligand, topology.atoms[0].name, [], metrics)]


def hydrogens_missing(inp: AuditInput) -> list[Fault]:
    target = _target(inp)
    counts = hydrogen_counts(target[1]) if target else None
    if target is None or counts is None or counts[0] <= counts[1]:
        return []
    ligand, topology = target
    metrics = {"n_expected": counts[0], "n_found": counts[1]}
    return [_fault("ligand_hydrogens_missing", ligand, topology.atoms[0].name, [], metrics)]


def bond_order_ambiguous(inp: AuditInput) -> list[Fault]:
    topology = load_topology(inp.ligand_topology)
    charge = round(topology.net_charge) if topology else 0
    faults = []
    for ligand in _first_copies(read_ligands(inp.structure)):
        bonds = ambiguous_bonds(ligand, charge)
        if bonds:
            atoms = sorted({name for bond in bonds for name in bond})
            faults.append(
                _fault("ligand_bond_order_ambiguous", ligand, bonds[0][0], atoms, {"n_bonds": len(bonds)})
            )
    return faults


DETECTORS: tuple[Detector, ...] = (
    name_mismatch,
    missing_params,
    high_penalty,
    charge_noninteger,
    hydrogens_missing,
    bond_order_ambiguous,
)
