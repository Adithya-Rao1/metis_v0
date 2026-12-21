"""GET /projects/{id}/export?format=pdf|sdf|csv (owner only; disclaimer in every format)."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import text

from backend.compounds import sandbox
from backend.exports.formats import ExportCompound, ExportRanking, to_csv, to_pdf, to_sdf
from backend.jobs.deps import Scope, get_registry, require_project, scope
from backend.ranking.service import latest_predictions, list_runs
from backend.schemas.interfaces import ModelRegistry

router = APIRouter(tags=["exports"])


def _training_data_credits(registry: ModelRegistry, endpoints: list[str]) -> list[str]:
    """Unique training-data attribution lines (CC BY etc.) from the model cards of the predicted endpoints."""
    out: list[str] = []
    for ep in endpoints:
        try:
            card = registry.model_card(ep)
        except (LookupError, RuntimeError):  # not published (any more): nothing to credit
            continue
        for d in card.datasets:
            line = str(d.get("attribution") or "").strip()
            if line and line not in out:
                out.append(line)
    return out


@router.get("/projects/{project_id}/export")
def export_project(
    project_id: uuid.UUID,
    format: Literal["pdf", "sdf", "csv"] = Query(...),
    sc: Scope = Depends(scope),
    registry: ModelRegistry = Depends(get_registry),
) -> Response:
    with sc.session() as s:
        proj = require_project(s, sc.user.id, project_id)
        comps = (
            s.execute(
                text(
                    "SELECT id, label, canonical_smiles FROM compound WHERE project_id = :pid AND owner_id = :uid ORDER BY created_at, id"
                ),
                {"pid": project_id, "uid": sc.user.id},
            )
            .mappings()
            .all()
        )
        latest = latest_predictions(s, sc.user.id, project_id)
        runs = list_runs(s, sc.user.id, project_id, limit=1)
        meas = s.execute(
            text(
                "SELECT m.compound_id, m.endpoint, m.value FROM measurement m JOIN compound c ON c.id = m.compound_id AND c.owner_id = m.owner_id "
                "WHERE c.project_id = :pid AND m.owner_id = :uid ORDER BY m.created_at, m.id"
            ),
            {"pid": project_id, "uid": sc.user.id},
        ).all()
    items = [
        ExportCompound(
            i + 1, c["label"], c["canonical_smiles"], {e: p for e, (_, p) in latest.get(c["id"], {}).items()}
        )
        for i, c in enumerate(comps)
    ]
    pos = {c["id"]: it for c, it in zip(comps, items)}
    ranking = None
    if runs:
        run = runs[0]
        by_id = {str(c["id"]): it for c, it in zip(comps, items)}
        for r in run["results"]:
            if r["compound_id"] in by_id:
                by_id[r["compound_id"]].ranked = r
        ranking = ExportRanking(
            run["created_at"].strftime("%Y-%m-%d %H:%M UTC"),
            run["config"]["lam"],
            [
                {
                    "endpoint": w["endpoint"],
                    "weight": w["weight"],
                    "higher_is_better": w["higher_is_better"],
                    "min": run["ranges"].get(w["endpoint"], {}).get("min"),
                    "max": run["ranges"].get(w["endpoint"], {}).get("max"),
                    "range_source": run["ranges"].get(w["endpoint"], {}).get("source", "n/a"),
                }
                for w in run["config"]["weights"]
            ],
            run["config"]["limits"],
        )
    for cid, ep, val in meas:
        if cid in pos:
            pos[cid].measured.setdefault(ep, []).append(val)
    endpoints = sorted({e for it in items for e in it.predictions} | {e for it in items for e in it.measured})
    credits = _training_data_credits(registry, sorted({e for it in items for e in it.predictions}))
    if format == "csv":
        body: str | bytes = to_csv(proj["name"], items, endpoints, credits, ranking)
        media, ext = "text/csv; charset=utf-8", "csv"
    elif format == "pdf":
        body = to_pdf(proj["name"], items, endpoints, credits, ranking)
        media, ext = "application/pdf", "pdf"
    else:
        if items:
            try:
                out = sandbox.run({"op": "conformers", "smiles": [it.canonical_smiles for it in items]})
            except sandbox.WorkerError:
                raise HTTPException(
                    status_code=503, detail="structure processing failed or timed out"
                ) from None
            confs = out.get("conformers") or []
            for it, cf in zip(items, confs):
                if cf.get("ok"):
                    it.molblock, it.conformer_method = cf["molblock"], cf["method"]
            missing = [it for it in items if it.molblock is None]
            if missing:  # fall back to honest 2D coordinates rather than failing the export
                from rdkit import Chem
                from rdkit.Chem import rdDepictor

                for it in missing:
                    m = Chem.MolFromSmiles(it.canonical_smiles)
                    rdDepictor.Compute2DCoords(m)
                    it.molblock = Chem.MolToMolBlock(m)
        body = to_sdf(proj["name"], items, credits, ranking)
        media, ext = "chemical/x-mdl-sdfile; charset=utf-8", "sdf"
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="metis_export.{ext}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
