"""Residue-class detectors: nonstandard residues, unmodeled hetero groups, metal sites."""

from __future__ import annotations

from typing import TYPE_CHECKING

import gemmi

from backend.mdprep import inspect as inspector
from backend.mdprep.audit.protein_ctx import (
    NO_ALTLOC,
    STANDARD,
    Ctx,
    context,
    is_chain_member,
    is_water,
    make_fault,
    number,
    residues,
)
from backend.mdprep.audit.schema import Fault, Metric

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput

COORD_SEARCH_A = 3.2


def _grouped(ctx: Ctx, keep) -> dict[tuple[str, str], list[int]]:
    groups: dict[tuple[str, str], list[int]] = {}
    for chain, res in residues(ctx.st):
        if keep(ctx, chain, res):
            groups.setdefault((chain, res.name), []).append(number(res))
    return groups


def _group_faults(code: str, groups: dict[tuple[str, str], list[int]]) -> list[Fault]:
    return [
        make_fault(code, chain, nums, {"count": len(nums)}, names=[name])
        for (chain, name), nums in sorted(groups.items())
    ]


def _is_nonstandard(ctx: Ctx, chain: str, res: gemmi.Residue) -> bool:
    return is_chain_member(res) and res.name not in STANDARD


def has_metal(res: gemmi.Residue) -> bool:
    return any(a.element.is_metal for a in res) and res.name.upper() not in inspector.IONS


def _is_unmodeled(ctx: Ctx, chain: str, res: gemmi.Residue) -> bool:
    if is_chain_member(res) or is_water(res) or ctx.is_ligand(chain, res):
        return False
    single_ion = len(res) == 1 and res.name.upper() in inspector.IONS
    return not (single_ion or (len(res) == 1 and has_metal(res)))


def nonstandard_residue(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    return _group_faults("nonstandard_residue", _grouped(ctx, _is_nonstandard))


def unmodeled_hetero(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    return _group_faults("unmodeled_hetero", _grouped(ctx, _is_unmodeled))


def _coordination_distance(ctx: Ctx, atom: gemmi.Atom) -> float | None:
    partners = (
        m.to_cra(ctx.st[0]).atom for m in ctx.ns.find_atoms(atom.pos, NO_ALTLOC, radius=COORD_SEARCH_A)
    )
    near = [atom.pos.dist(p.pos) for p in partners if not p.element.is_metal and p.element.name != "C"]
    return min(near) if near else None


def metal_site(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    sites: dict[str, list[tuple[int, float | None]]] = {}
    names: dict[str, set[str]] = {}
    for chain, res in residues(ctx.st):
        if is_chain_member(res) or is_water(res) or not has_metal(res):
            continue
        names.setdefault(chain, set()).add(res.name)
        for a in res:
            if a.element.is_metal:
                sites.setdefault(chain, []).append((number(res), _coordination_distance(ctx, a)))
    out = []
    for chain, found in sorted(sites.items()):
        dists = [d for _, d in found if d is not None]
        metrics: dict[str, Metric] = {"n_metals": len(found)}
        if dists:
            metrics["min_coord_distance_a"] = round(min(dists), 2)
        out.append(
            make_fault("metal_site", chain, sorted({n for n, _ in found}), metrics, names=names[chain])
        )
    return out
