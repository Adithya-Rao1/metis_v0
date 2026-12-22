"""Chain-level detectors: breaks, truncated termini, duplicate residue numbers, insertion codes."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import gemmi

from backend.mdprep.audit.protein_ctx import context, make_fault, number, residues
from backend.mdprep.audit.schema import Fault

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput


def chain_gap(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    out = []
    for chain, runs in sorted(ctx.report.gaps.items()):
        for first, last in runs:
            flanks = [first - 1, last + 1]
            metrics = {"gap_length": last - first + 1, **ctx.ligand_metric(ctx.atoms_of(chain, flanks))}
            out.append(make_fault("chain_gap", chain, list(range(first - 1, last + 2)), metrics))
    return out


def _missing_ends(poly: gemmi.ResidueSpan, total: int) -> list[tuple[int, list[int]]]:
    """(terminal residue, missing author numbers) for each truncated end; numbers extrapolate the terminal numbering."""
    first, last = poly[0], poly[len(poly) - 1]
    if first.label_seq is None or last.label_seq is None:
        return []
    n_first, n_last = number(first), number(last)
    n_missing, c_missing = first.label_seq - 1, total - last.label_seq
    ends = [
        (n_first, list(range(n_first - n_missing, n_first))),
        (n_last, list(range(n_last + 1, n_last + 1 + c_missing))),
    ]
    return [(terminal, absent) for terminal, absent in ends if absent]


def terminus_truncated(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    out = []
    for chain in sorted(ctx.report.protein_chains):
        poly = ctx.st[0][chain].get_polymer()
        entity = ctx.st.get_entity_of(poly)
        if entity is None:
            continue
        for terminal, absent in _missing_ends(poly, len(entity.full_sequence)):
            metrics = {"missing_residues": len(absent), **ctx.ligand_metric(ctx.atoms_of(chain, [terminal]))}
            out.append(make_fault("terminus_truncated", chain, absent, metrics))
    return out


def _repeated_atoms(res: gemmi.Residue) -> int:
    return max(Counter((a.name, a.altloc) for a in res).values(), default=1)


def duplicate_residue_id(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    copies: Counter[tuple[str, int, str]] = Counter()
    for chain, res in residues(ctx.st):
        copies[(chain, number(res), res.seqid.icode)] += _repeated_atoms(res)
    return [
        make_fault("duplicate_residue_id", chain, [num], {"count": count})
        for (chain, num, _), count in sorted(copies.items())
        if count > 1
    ]


def insertion_code(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    coded: dict[str, list[int]] = {}
    for chain, res in residues(ctx.st):
        if res.seqid.icode != " ":
            coded.setdefault(chain, []).append(number(res))
    return [
        make_fault("insertion_code", chain, nums, {"count": len(nums)})
        for chain, nums in sorted(coded.items())
    ]
