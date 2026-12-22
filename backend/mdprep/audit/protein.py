"""Protein and system detectors, one per catalog code, and the per-chain residue strips."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from backend.mdprep.audit import protein_atoms, protein_chain, protein_chem, protein_hetero
from backend.mdprep.audit.protein_ctx import Ctx, context, number
from backend.mdprep.audit.schema import ChainStrip, Fault, ResidueCell, ResidueState

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput

Detector = Callable[["AuditInput"], list[Fault]]
DETECTOR_BY_CODE: dict[str, Detector] = {
    "chain_gap": protein_chain.chain_gap,
    "terminus_truncated": protein_chain.terminus_truncated,
    "missing_atoms": protein_atoms.missing_atoms,
    "altloc": protein_atoms.altloc,
    "partial_occupancy": protein_atoms.partial_occupancy,
    "zero_occupancy": protein_atoms.zero_occupancy,
    "nonstandard_residue": protein_hetero.nonstandard_residue,
    "unmodeled_hetero": protein_hetero.unmodeled_hetero,
    "metal_site": protein_hetero.metal_site,
    "steric_clash": protein_atoms.steric_clash,
    "ambiguous_protonation": protein_chem.ambiguous_protonation,
    "disulfide_geometry": protein_chem.disulfide_geometry,
    "duplicate_residue_id": protein_chain.duplicate_residue_id,
    "insertion_code": protein_chain.insertion_code,
    "unknown_element": protein_atoms.unknown_element,
}
DETECTORS: tuple[Detector, ...] = tuple(DETECTOR_BY_CODE.values())


def _states(inp: AuditInput, ctx: Ctx) -> dict[tuple[str, int], ResidueState]:
    states: dict[tuple[str, int], ResidueState] = {}
    clash = protein_atoms.clashing_residues(ctx)
    marks: list[tuple[ResidueState, set[tuple[str, int]]]] = [
        ("clash", {(c, n) for c, nums in clash.items() for n in nums}),
        ("nonstandard", _located(protein_hetero.nonstandard_residue(inp))),
        ("altloc", _located(protein_atoms.altloc(inp))),
        ("partial_occupancy", _located(protein_atoms.partial_occupancy(inp))),
    ]
    for state, keys in marks:
        for key in keys:
            states.setdefault(key, state)
    return states


def _located(faults: list[Fault]) -> set[tuple[str, int]]:
    return {(f.chain or "", n) for f in faults for n in f.residues}


def _missing_names(ctx: Ctx, chain: str, run: tuple[int, int]) -> list[str]:
    poly = ctx.st[0][chain].get_polymer()
    entity = ctx.st.get_entity_of(poly)
    nxt = next((r for r in poly if number(r) == run[1] + 1), None)
    count = run[1] - run[0] + 1
    if entity is None or nxt is None or nxt.label_seq is None:
        return [""] * count
    end = nxt.label_seq - 1
    return list(entity.full_sequence[end - count : end])


def strips(inp: AuditInput) -> list[ChainStrip]:
    ctx = context(inp)
    states = _states(inp, ctx)
    out = []
    for chain, (first, last, _) in sorted(ctx.report.protein_chains.items()):
        runs = {b + 1: (a, b) for a, b in ctx.report.gaps.get(chain, [])}
        cells: list[ResidueCell] = []
        for res in ctx.st[0][chain].get_polymer():
            run = runs.get(number(res))
            if run:
                names = _missing_names(ctx, chain, run)
                cells += [
                    ResidueCell(number=n, name=nm, state="missing")
                    for n, nm in zip(range(run[0], run[1] + 1), names, strict=True)
                ]
            state = states.get((chain, number(res)), "ok")
            cells.append(ResidueCell(number=number(res), name=res.name, state=state))
        out.append(ChainStrip(chain=chain, first=first, last=last, cells=cells))
    return out
