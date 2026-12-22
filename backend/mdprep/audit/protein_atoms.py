"""Atom-level detectors: missing atoms, altlocs, occupancy, unknown elements, steric clashes."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import gemmi

from backend.mdprep.audit.protein_ctx import (
    BACKBONE,
    NO_ALTLOC,
    SIDE_CHAINS,
    STANDARD,
    Ctx,
    context,
    is_chain_member,
    is_water,
    make_fault,
    number,
    parent_name,
    residues,
)
from backend.mdprep.audit.schema import Fault, Metric

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput

CLASH_A = 2.0
PARTIAL_MAX = 0.999
Probe = Callable[[gemmi.Residue], tuple[dict[str, Metric], list[str]] | None]


def _per_residue(ctx: Ctx, code: str, probe: Probe) -> list[Fault]:
    out = []
    for chain, res in residues(ctx.st):
        found = None if is_water(res) else probe(res)
        if found:
            out.append(make_fault(code, chain, [number(res)], found[0], found[1], [res.name]))
    return out


def _missing(res: gemmi.Residue) -> tuple[dict[str, Metric], list[str]] | None:
    if not is_chain_member(res) or res.name not in STANDARD:
        return None
    expected = {*BACKBONE, *SIDE_CHAINS[parent_name(res.name)].split()}
    absent = sorted(expected - {a.name for a in res})
    return ({"atoms_missing": len(absent)}, absent) if absent else None


def _altloc(res: gemmi.Residue) -> tuple[dict[str, Metric], list[str]] | None:
    alt = [a for a in res if a.altloc != NO_ALTLOC]
    if not alt:
        return None
    metrics: dict[str, Metric] = {
        "n_locations": len({a.altloc for a in alt}),
        "max_occupancy": round(max(a.occ for a in alt), 2),
    }
    return metrics, []


def _partial(res: gemmi.Residue) -> tuple[dict[str, Metric], list[str]] | None:
    low = [a for a in res if a.altloc == NO_ALTLOC and 0 < a.occ < PARTIAL_MAX]
    return ({"occupancy": round(min(a.occ for a in low), 2)}, []) if low else None


def _zero(res: gemmi.Residue) -> tuple[dict[str, Metric], list[str]] | None:
    zero = [a.name for a in res if a.occ == 0]
    return ({"atoms_zero_occ": len(zero)}, zero) if zero else None


def missing_atoms(inp: AuditInput) -> list[Fault]:
    return _per_residue(context(inp), "missing_atoms", _missing)


def altloc(inp: AuditInput) -> list[Fault]:
    return _per_residue(context(inp), "altloc", _altloc)


def partial_occupancy(inp: AuditInput) -> list[Fault]:
    return _per_residue(context(inp), "partial_occupancy", _partial)


def zero_occupancy(inp: AuditInput) -> list[Fault]:
    return _per_residue(context(inp), "zero_occupancy", _zero)


def unknown_element(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    found: dict[str, list[tuple[int, str]]] = {}
    for chain, res in residues(ctx.st):
        for a in res:
            if a.element.name == "X":
                found.setdefault(chain, []).append((number(res), a.name))
    return [
        make_fault(
            "unknown_element", chain, sorted({n for n, _ in hits}), {"count": len(hits)}, [a for _, a in hits]
        )
        for chain, hits in sorted(found.items())
    ]


def _linked(ctx: Ctx) -> set[frozenset[tuple[str, int]]]:
    return {
        frozenset(
            {
                (c.partner1.chain_name, number(c.partner1.res_id)),
                (c.partner2.chain_name, number(c.partner2.res_id)),
            }
        )
        for c in ctx.st.connections
    }


def _is_bonded_pair(c: gemmi.ContactSearch.Result, linked: set[frozenset[tuple[str, int]]]) -> bool:
    a1, a2 = c.partner1, c.partner2
    key = frozenset({(a1.chain.name, number(a1.residue)), (a2.chain.name, number(a2.residue))})
    disulfide = a1.atom.name == a2.atom.name == "SG"
    metal = a1.atom.element.is_metal or a2.atom.element.is_metal
    other_water = is_water(a1.residue) or is_water(a2.residue)
    other_alt = NO_ALTLOC not in (a1.atom.altloc, a2.atom.altloc) and a1.atom.altloc != a2.atom.altloc
    return key in linked or disulfide or metal or other_water or other_alt


def _clash_pairs(ctx: Ctx) -> list[gemmi.ContactSearch.Result]:
    search = gemmi.ContactSearch(CLASH_A)
    search.ignore = gemmi.ContactSearch.Ignore.AdjacentResidues
    linked = _linked(ctx)
    return [c for c in search.find_contacts(ctx.ns) if c.image_idx == 0 and not _is_bonded_pair(c, linked)]


def _clashes_by_chain(ctx: Ctx) -> dict[str, list[gemmi.ContactSearch.Result]]:
    by_chain: dict[str, list[gemmi.ContactSearch.Result]] = {}
    for c in _clash_pairs(ctx):
        for chain in {c.partner1.chain.name, c.partner2.chain.name}:
            by_chain.setdefault(chain, []).append(c)
    return by_chain


def _clash_numbers(chain: str, pairs: list[gemmi.ContactSearch.Result]) -> list[int]:
    return sorted(
        {number(p.residue) for c in pairs for p in (c.partner1, c.partner2) if p.chain.name == chain}
    )


def clashing_residues(ctx: Ctx) -> dict[str, list[int]]:
    return {chain: _clash_numbers(chain, pairs) for chain, pairs in _clashes_by_chain(ctx).items()}


def steric_clash(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    out = []
    for chain, pairs in sorted(_clashes_by_chain(ctx).items()):
        metrics: dict[str, Metric] = {
            "min_distance_a": round(min(c.dist for c in pairs), 2),
            "n_pairs": len(pairs),
        }
        out.append(make_fault("steric_clash", chain, _clash_numbers(chain, pairs), metrics))
    return out
