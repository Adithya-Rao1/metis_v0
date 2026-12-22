"""/qsar: train a QSAR model from a CSV of measured activities (or a ChEMBL target, when the operator allows fetching),
read the validation report, and predict new structures with an interval and an applicability-domain flag.

Mounted only when METIS_ENABLE_QSAR is set (backend/main.py); otherwise every /qsar request is a 404. Auth + CSRF on
every route through `current_user` (the accounts dependency: session, terms, CSRF double-submit on mutating methods);
creating jobs and predicting are rate limited per user. Each job lives in a folder owned by the caller; any other
user, and any unknown id, gets the same 404. Messages are fixed text: they never echo uploaded content."""

from __future__ import annotations

import csv
import json
import logging
import math
import shutil
from pathlib import Path
from typing import Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.accounts.hooks import on_account_deleted

from . import chembl, csvcheck, limits, ratelimit, runner, store
from .auth import current_user
from .errors import QsarError

log = logging.getLogger("metis.qsar")
router = APIRouter(prefix="/qsar", tags=["qsar"])


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JobReq(_Base):
    source: Literal["csv", "chembl"]
    # the size cap itself is csvcheck's (413 too_large); this only bounds what pydantic holds in memory
    csv_b64: str | None = Field(default=None, max_length=2 * 1024 * 1024)
    smiles_col: str | None = Field(default=None, max_length=limits.MAX_COLNAME_LEN)
    value_col: str | None = Field(default=None, max_length=limits.MAX_COLNAME_LEN)
    value_unit: Literal["nM", "uM", "raw"] = "nM"
    log_transform: bool = (
        True  # only used with value_unit "raw"; nM and uM values are always -log10 transformed
    )
    chembl_target: str | None = Field(default=None, max_length=24)
    activity_type: Literal["IC50", "Ki", "Kd", "EC50"] = "IC50"
    preset: Literal["fast", "standard"] = "fast"
    split: Literal["scaffold", "cluster"] = "scaffold"


class TestPoint(BaseModel):
    smiles: str
    y: float
    pred: float
    lo: float | None = None
    hi: float | None = None
    similarity: float | None = None
    in_domain: bool | None = None


class ModelScore(BaseModel):
    name: str
    cv_rmse: float | None = None
    test_rmse: float | None = None
    selected: bool


class JobData(BaseModel):
    test: list[TestPoint]
    models: list[ModelScore]


class PredictReq(_Base):
    smiles: list[str] = Field(min_length=1, max_length=limits.MAX_PREDICT_SMILES)


def _err(e: QsarError) -> HTTPException:
    return HTTPException(status_code=e.status, detail={"code": e.code, "message": e.message})


def _owner(user) -> str:
    return str(user.id)


def _parse(model: type[BaseModel], raw: bytes):
    try:
        return model.model_validate_json(raw)
    except ValidationError:
        raise QsarError("bad_request", "The request body is invalid.", 422) from None


def _discard(d: Path) -> None:
    """Remove a job folder created for a request that then failed, so it never counts against the quota."""
    shutil.rmtree(d, ignore_errors=True)


def _quota(owner: str) -> None:
    if store.count_active(owner) >= limits.MAX_ACTIVE_PER_USER:
        raise QsarError("quota", "Too many jobs are queued or running; wait for one to finish.", 429)
    if store.count_jobs(owner) >= limits.MAX_JOBS_PER_USER:
        raise QsarError(
            "job_limit", f"You hold {limits.MAX_JOBS_PER_USER} jobs; they expire after 14 days.", 429
        )
    if store.user_bytes(owner) >= limits.MAX_USER_BYTES:
        raise QsarError("storage_quota", "Your QSAR storage limit is reached.", 429)


def _public(meta: dict) -> dict:
    out = {"id": meta["id"], "state": meta["state"]}
    if meta["state"] in ("queued", "running") and meta.get("stage"):
        out["stage"] = meta["stage"]
    for k in ("error_code", "error", "result"):
        if k in meta:
            out[k] = meta[k]
    return out


def _get_job(user, jid: str) -> Path:
    d = store.job_dir(_owner(user), jid)
    if d is None:
        raise QsarError("not_found", "Job not found.", 404)
    return d


def _done(user, jid: str) -> tuple[Path, dict]:
    d = _get_job(user, jid)
    meta = store.read_meta(d)
    if meta["state"] != "done":
        raise QsarError("not_ready", "The result is not ready.", 409)
    return d, meta


@router.post("/jobs", status_code=202, dependencies=[Depends(ratelimit.qsar_limit)])
async def post_job(request: Request, user=Depends(current_user)):
    try:
        req = _parse(JobReq, await request.body())
        owner = _owner(user)
        params: dict = {
            "source": req.source,
            "preset": req.preset,
            "split": req.split,
            "value_unit": req.value_unit,
            "log_transform": req.log_transform,
            "activity_type": req.activity_type,
        }
        staged: bytes | None = None
        if req.source == "csv":
            if not (req.csv_b64 and req.smiles_col and req.value_col):
                raise QsarError("bad_request", "csv_b64, smiles_col and value_col are required.", 422)
            staged = csvcheck.validate(req.csv_b64, req.smiles_col, req.value_col)  # before any folder exists
        else:
            if not chembl.fetch_enabled():
                raise QsarError("fetch_disabled", "Fetch failed.", 503)
            params["chembl_target"] = chembl.check_target(req.chembl_target or "")
        _quota(owner)
        if not runner.has_room():
            raise QsarError("busy", "The queue is full; try again later.", 503)
        if req.source == "chembl":
            ratelimit.fetch_limit(request, user)
        jid, d = store.new_job(owner, params)
        try:
            if staged is not None:
                store.write_input(d, "input.csv", staged)
            runner.submit(d)
        except BaseException:
            _discard(d)
            raise
        return {"id": jid}
    except QsarError as e:
        raise _err(e) from None


@router.get("/jobs")
def list_jobs(user=Depends(current_user)):
    out = []
    for m in store.list_jobs(_owner(user)):
        p = m.get("params", {})
        item = {
            "id": m["id"],
            "state": m["state"],
            "created": m["created"],
            "source": p.get("source"),
            "preset": p.get("preset"),
        }
        if "n_rows" in m:
            item["n_rows"] = m["n_rows"]
        out.append(item)
    return {"jobs": out}


@router.get("/jobs/{jid}")
def get_job(jid: str, user=Depends(current_user)):
    try:
        return _public(store.read_meta(_get_job(user, jid)))
    except QsarError as e:
        raise _err(e) from None


@router.delete("/jobs/{jid}", status_code=204)
def delete_job(jid: str, user=Depends(current_user)):
    try:
        d = _get_job(user, jid)
        runner.cancel(d)
        store.remove_job(d)
        return Response(status_code=204)
    except QsarError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/report.md")
def get_report(jid: str, user=Depends(current_user)):
    try:
        d, meta = _done(user, jid)
        f = d / "run" / "report.md"
        if not f.is_file() or f.is_symlink():
            raise QsarError("not_ready", "The report is not ready.", 409)
        text = f.read_text()
        att = meta.get("attribution")
        if att and att not in text:  # the attribution can never be missing from a ChEMBL-derived download
            text += f"\n\n## Data attribution\n\n{att}\n"
        return Response(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
        )
    except QsarError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/figure/{name}.png")
def get_figure(jid: str, name: Literal["fig_parity", "fig_models"], user=Depends(current_user)):
    try:
        d, _ = _done(user, jid)
        f = d / "run" / f"{name}.png"
        if not f.is_file() or f.is_symlink():
            raise QsarError("not_found", "Figure not found.", 404)
        return Response(
            f.read_bytes(),
            media_type="image/png",
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
        )
    except QsarError as e:
        raise _err(e) from None


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _read_run_file(f: Path) -> str:
    if not f.is_file() or f.is_symlink() or f.stat().st_size > limits.MAX_RUN_FILE_BYTES:
        raise QsarError("not_found", "Data not found.", 404)
    return f.read_text()


def _test_points(run: Path) -> list[TestPoint]:
    out = []
    for row in csv.DictReader(_read_run_file(run / "test_predictions.csv").splitlines()):
        y, pred = _num(row.get("y")), _num(row.get("pred"))
        if y is None or pred is None:
            continue
        flag = (row.get("in_domain") or "").strip().lower()
        out.append(
            TestPoint(
                smiles=(row.get("smiles") or "")[: limits.MAX_SMILES_LEN],
                y=y,
                pred=pred,
                lo=_num(row.get("lo")),
                hi=_num(row.get("hi")),
                similarity=_num(row.get("similarity")),
                in_domain=flag == "true" if flag in ("true", "false") else None,
            )
        )
        if len(out) >= limits.MAX_DATA_POINTS:
            break
    return out


def _model_scores(run: Path) -> list[ModelScore]:
    try:
        m = json.loads(_read_run_file(run / "metrics.json"))
        return [
            ModelScore(
                name=str(r["model"])[:40],
                cv_rmse=_num(r.get("cv_rmse")),
                test_rmse=_num(r.get("test_rmse")),
                selected=r["model"] == m.get("best_model"),
            )
            for r in m["models"][: limits.MAX_DATA_MODELS]
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise QsarError("not_found", "Data not found.", 404) from None


@router.get("/jobs/{jid}/data")
def get_data(jid: str, user=Depends(current_user)):
    try:
        d, _ = _done(user, jid)
        data = JobData(test=_test_points(d / "run"), models=_model_scores(d / "run"))
        return Response(
            data.model_dump_json(),
            media_type="application/json",
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
        )
    except QsarError as e:
        raise _err(e) from None


def _check_smiles(smiles: list[str]) -> None:
    for s in smiles:
        if not s.strip() or len(s) > limits.MAX_SMILES_LEN or not s.isascii() or not s.isprintable():
            raise QsarError(
                "bad_smiles",
                f"Each SMILES must be 1 to {limits.MAX_SMILES_LEN} printable ASCII characters.",
                422,
            )


@router.post("/jobs/{jid}/predict", dependencies=[Depends(ratelimit.qsar_predict_limit)])
async def post_predict(jid: str, request: Request, user=Depends(current_user)):
    try:
        req = _parse(PredictReq, await request.body())
        _check_smiles(req.smiles)
        _, meta = _done(user, jid)
        rows = await anyio.to_thread.run_sync(runner.run_predict, _owner(user), jid, req.smiles)
        out: dict = {"predictions": rows}
        if meta.get("attribution"):
            out["attribution"] = meta["attribution"]
        return out
    except QsarError as e:
        raise _err(e) from None


@on_account_deleted
def _forget_user(app, uid) -> None:
    """DELETE /account/data: kill the user's running jobs and remove their QSAR job folders (nothing is logged)."""
    runner.cancel_owner(str(uid))
    store.delete_owner(str(uid))
