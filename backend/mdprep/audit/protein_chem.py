"""Chemistry detectors: disulfide geometry and titratable residues near the working pH."""

from __future__ import annotations

from itertools import combinations
from typing import TYPE_CHECKING

import gemmi

from backend.mdprep.audit.protein_ctx import Ctx, context, make_fault, number, residues
from backend.mdprep.audit.schema import Fault, Metric

if TYPE_CHECKING:
    from backend.mdprep.audit.engine import AuditInput

Key = tuple[str, int]
SS_MIN_A, SS_MAX_A = 1.8, 2.3  # bonded S-S range
SS_CANDIDATE_A = 3.0
PKA_WINDOW = 1.0
PKA_MODEL = {
    "HIS": 6.5,
    "ASP": 3.9,
    "GLU": 4.3,
    "CYS": 8.3,
    "TYR": 10.1,
    "LYS": 10.5,
}  # model-compound values


def _sulfurs(ctx: Ctx) -> dict[Key, gemmi.Position]:
    return {
        (chain, number(res)): res["SG"][0].pos
        for chain, res in residues(ctx.st)
        if res.name in ("CYS", "CYX") and res.find_atom("SG", "*")
    }


def _cysteine_names(ctx: Ctx) -> dict[Key, str]:
    return {(chain, number(res)): res.name for chain, res in residues(ctx.st) if res.name in ("CYS", "CYX")}


def _declared(ctx: Ctx) -> set[frozenset[Key]]:
    return {
        frozenset(
            {
                (c.partner1.chain_name, number(c.partner1.res_id)),
                (c.partner2.chain_name, number(c.partner2.res_id)),
            }
        )
        for c in ctx.st.connections
        if c.type == gemmi.ConnectionType.Disulf
    }


def _ss_distances(ctx: Ctx) -> tuple[dict[frozenset[Key], float], set[frozenset[Key]]]:
    sg, declared = _sulfurs(ctx), _declared(ctx)
    close = {frozenset(p) for p in combinations(sg, 2) if sg[p[0]].dist(sg[p[1]]) <= SS_CANDIDATE_A}
    pairs = close | {d for d in declared if d <= sg.keys()}
    return {p: sg[min(p)].dist(sg[max(p)]) for p in pairs}, declared


def disulfide_geometry(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    distances, declared = _ss_distances(ctx)
    cysteines = _cysteine_names(ctx)
    out = []
    for pair, dist in sorted(distances.items(), key=lambda kv: sorted(kv[0])):
        if pair in declared and SS_MIN_A <= dist <= SS_MAX_A:
            continue
        keys = sorted(pair)
        (chain, first), (_, second) = keys
        metrics: dict[str, Metric] = {"ss_distance_a": round(dist, 2)}
        names = [cysteines[k] for k in keys]
        out.append(make_fault("disulfide_geometry", chain, [first, second], metrics, names=names))
    return out


def _bonded_cysteines(ctx: Ctx) -> set[Key]:
    distances, declared = _ss_distances(ctx)
    return {k for p, d in distances.items() if p in declared or SS_MIN_A <= d <= SS_MAX_A for k in p}


def ambiguous_protonation(inp: AuditInput) -> list[Fault]:
    ctx = context(inp)
    bonded = _bonded_cysteines(ctx)
    out = []
    for chain, res in residues(ctx.st):
        pka = PKA_MODEL.get(res.name)
        if pka is None or (chain, number(res)) in bonded or abs(pka - ctx.ph) > PKA_WINDOW:
            continue
        metrics: dict[str, Metric] = {"pka": pka, "ph": ctx.ph, "delta_to_default": round(pka - ctx.ph, 2)}
        out.append(make_fault("ambiguous_protonation", chain, [number(res)], metrics, names=[res.name]))
    return out
