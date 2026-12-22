"""/mdprep: inspect a structure, build GROMACS inputs for a protein-ligand system, and analyse a finished trajectory.

Auth is required on every route. Each job lives in a folder owned by the caller; other users get 404. Metis does not run
the simulation: the bundle's run.sh is run by the user, and the result files are uploaded back for analysis."""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import os
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from backend.accounts.hooks import on_account_deleted
from backend.dockprep.fetch import fetch_enabled

from . import advanced as adv
from . import forcefields as ff
from . import exports, limits, protocol_edit, runner, simulation, store, tools
from .audit import api as audit_api
from .audit.api import AuditReq, AuditResponse, DecisionsReq
from .auth import current_user
from .errors import MdprepError
from .fetch import check_pdb_id, download_entry
from .limits import MAX_ACTIVE_PER_USER, MAX_TRAJECTORY_BYTES, MAX_UPLOAD_BYTES

log = logging.getLogger("metis.mdprep")
router = APIRouter(prefix="/mdprep", tags=["mdprep"])

RESULT_FILES = {"prod.xtc": MAX_TRAJECTORY_BYTES, "prod.tpr": 200 * 1024**2, "em.gro": 200 * 1024**2}


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StructReq(_Base):
    pdb_id: str | None = Field(default=None, max_length=8)
    file_b64: str | None = Field(default=None, max_length=MAX_UPLOAD_BYTES * 4 // 3 + 16)
    filename: str | None = Field(default=None, max_length=200)  # only its extension is used
    strip_glycans: bool = False


class PrepareReq(StructReq):
    ligand: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{1,5}$")
    ligand_smiles: str | None = Field(default=None, max_length=2000)
    chains: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9]{1,4}$")]] | None = Field(
        default=None, max_length=50
    )
    ph: float = Field(default=7.0, ge=0, le=14)
    membrane: bool = False
    buffer: float = Field(default=12.0, ge=8, le=30)
    salt: float = Field(default=0.15, ge=0, le=1.0)
    temperature: float = Field(default=303.15, ge=250, le=400)
    prod_ns: float = Field(default=100.0, gt=0, le=2000)
    protein_ff: Literal[tuple(ff.PROTEIN)] = ff.DEFAULT_PROTEIN
    water_model: Literal[tuple(ff.WATER)] = ff.DEFAULT_WATER
    ligand_ff: Literal[tuple(ff.LIGAND)] = ff.DEFAULT_LIGAND
    advanced: adv.AdvancedSpec | None = None  # needs METIS_ENABLE_MD_ADVANCED
    audit_job: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")  # job whose audit decisions apply


class ProtocolReq(_Base):
    protocol: adv.Protocol


class AnalyzeReq(_Base):
    max_frames: int = Field(default=600, ge=20, le=5000)


def _err(e: MdprepError) -> HTTPException:
    return HTTPException(status_code=e.status, detail={"code": e.code, "message": e.message})


def _owner(user) -> str:
    return str(user.id)


def _validate_input(req: StructReq) -> tuple[str, bytes] | None:
    """Check the structure source BEFORE any job folder exists; returns (file name, bytes) to stage, or None for a
    PDB id (fetched by the worker)."""
    if bool(req.pdb_id) == bool(req.file_b64):
        raise MdprepError("bad_request", "Provide exactly one of pdb_id or file_b64.", 422)
    if req.pdb_id:
        check_pdb_id(req.pdb_id)
        return None
    try:
        raw = base64.b64decode(req.file_b64 or "", validate=True)
    except (binascii.Error, ValueError):
        raise MdprepError("bad_request", "file_b64 is not valid base64.", 422) from None
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise MdprepError("bad_request", "Structure file is empty or too large.", 422)
    ext = ".pdb" if (req.filename or "").lower().endswith(".pdb") else ".cif"
    return f"input{ext}", raw


async def _stage(req: StructReq) -> tuple[tuple[str, bytes] | None, dict[str, bytes]]:
    """The structure to stage in the job folder and any ligand definitions. A PDB id is downloaded here, on the API host
    (allowlisted RCSB, size-limited), so the worker that runs the job never touches the internet. With fetching off the
    id is left for the job, which then fails with fetch_disabled as before."""
    staged = _validate_input(req)
    if staged or not req.pdb_id or not fetch_enabled():
        return staged, {}
    raw, comps = await anyio.to_thread.run_sync(download_entry, req.pdb_id)
    return ("input.cif", raw), comps


def _write_staged(d: Path, staged: tuple[str, bytes] | None, comps: dict[str, bytes]) -> None:
    if staged:
        store.write_input(d, staged[0], staged[1])
    for name, data in comps.items():
        store.write_input(d, f"comp_{name}.cif", data)


def _discard(d: Path) -> None:
    """Remove a job folder that was created for a request that then failed, so it never counts against the quota."""
    shutil.rmtree(d, ignore_errors=True)


def _public(meta: dict) -> dict:
    out = {k: meta[k] for k in ("id", "kind", "state", "created") if k in meta}
    for k in ("error_code", "error", "result"):
        if k in meta:
            out[k] = meta[k]
    return out


def _quota(owner: str) -> None:
    if store.count_active(owner) >= MAX_ACTIVE_PER_USER:
        raise MdprepError("quota", "Too many jobs are queued or running; wait for one to finish.", 429)
    if store.count_jobs(owner) >= limits.MAX_JOBS_PER_USER:
        raise MdprepError(
            "job_limit", f"You hold {limits.MAX_JOBS_PER_USER} jobs; they expire after 14 days.", 429
        )
    if store.user_bytes(owner) >= limits.MAX_USER_BYTES:
        raise MdprepError("storage_quota", "Your MD job storage limit is reached.", 429)


def _need(needs: tuple[str, ...], op: str | None = None) -> None:
    """Refuse when this server lacks a program the job needs. In burst mode the ops that run on the worker never start
    those programs here, so the worker's own check applies and this one is skipped."""
    from backend.burst import runtime
    from backend.burst import settings as burst

    if op in runtime.REMOTE_OPS and burst.enabled():
        return
    if m := tools.missing(needs):
        raise MdprepError("tools_missing", "This server lacks: " + ", ".join(m) + ".", 503)


@router.get("/forcefields")
def get_forcefields(user=Depends(current_user)):
    return ff.catalog()


@router.get("/tools")
def get_tools(user=Depends(current_user)):
    return {
        "available": tools.availability(),
        "prep_needs": tools.PREP_NEEDS,
        "analysis_needs": tools.ANALYSIS_NEEDS,
    }


@router.post("/inspect")
async def post_inspect(req: StructReq, user=Depends(current_user)):
    """Say what the structure contains and whether it can be prepared. Synchronous; the child gets a 60 s limit."""
    try:
        _need(("gemmi",))
        owner = _owner(user)
        staged = _validate_input(req)
        _quota(owner)
        jid, d = store.new_job(
            owner, "inspect", {"pdb_id": (req.pdb_id or "").upper(), "strip_glycans": req.strip_glycans}
        )
        try:
            if staged:
                store.write_input(d, staged[0], staged[1])
        except BaseException:
            _discard(d)
            raise
        await anyio.to_thread.run_sync(runner._run, "inspect", d)
        return _public(store.read_meta(d))
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs", status_code=202)
async def post_prepare(req: PrepareReq, user=Depends(current_user)):
    try:
        _need(tools.PREP_NEEDS, "prepare")
        owner = _owner(user)
        staged, comps = await _stage(req)  # a rejected request must leave no job folder and use no quota
        _quota(owner)
        if not runner.has_room():
            raise MdprepError("busy", "The preparation queue is full; try again later.", 503)
        if req.advanced is not None:
            _need_advanced()
            if req.membrane:
                raise MdprepError("not_supported", "Advanced mode supports soluble systems only for now.", 422)
            try:
                p = req.advanced.protocol
                adv.check_output_volume(p.prod.ns if p.prod.ns is not None else req.prod_ns, p.output.xtc_every_ps)
            except ValueError as e:
                raise MdprepError("bad_request", str(e), 422) from None
        audit_src = _get_job(user, req.audit_job) if req.audit_job else None
        params = req.model_dump(exclude={"file_b64", "filename"})
        params["pdb_id"] = (req.pdb_id or "").upper()
        jid, d = store.new_job(owner, "prepare", params)
        try:
            _write_staged(d, staged, comps)
            if audit_src:
                audit_api.attach(audit_src, d)
            runner.submit("prepare", d)
        except BaseException:
            _discard(d)
            raise
        return {"id": jid, "state": "queued"}
    except MdprepError as e:
        raise _err(e) from None


def _need_advanced() -> None:
    if not adv.enabled():
        raise MdprepError("not_available", "Advanced mode is not enabled on this server.", 404)


@router.post("/jobs/{jid}/protocol")
def post_protocol(jid: str, req: ProtocolReq, user=Depends(current_user)):
    """Replace the protocol of a prepared system (MDP files, run.sh, stages) before it is run."""
    try:
        _need_advanced()
        d = _get_job(user, jid)
        meta = store.read_meta(d)
        if meta["state"] != "done" or meta["kind"] != "prepare":
            raise MdprepError("not_ready", "Prepare the system first.", 409)
        try:
            return protocol_edit.apply(d, meta.get("params", {}), req.protocol)
        except ValueError as e:
            raise MdprepError("bad_request", str(e), 422) from None
    except MdprepError as e:
        raise _err(e) from None


class AdvInspectReq(StructReq):
    chains: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9]{1,4}$")]] | None = Field(default=None, max_length=50)
    ph: float = Field(default=7.0, ge=0, le=14)


@router.post("/advinspect", status_code=202)
async def post_advinspect(req: AdvInspectReq, user=Depends(current_user)):
    """PROPKA pKa values and chain-end facts for the advanced editor. An ordinary job: poll GET /mdprep/jobs/{id}."""
    try:
        _need_advanced()
        _need(("gemmi", "pdb2pqr"))
        owner = _owner(user)
        staged, comps = await _stage(req)
        _quota(owner)
        if not runner.has_room():
            raise MdprepError("busy", "The preparation queue is full; try again later.", 503)
        params = {"pdb_id": (req.pdb_id or "").upper(), "strip_glycans": req.strip_glycans, "chains": req.chains, "ph": req.ph}
        jid, d = store.new_job(owner, "advinspect", params)
        try:
            _write_staged(d, staged, comps)
            runner.submit("advinspect", d)
        except BaseException:
            _discard(d)
            raise
        return {"id": jid, "state": "queued"}
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs/{jid}/audit")
def post_audit(jid: str, req: AuditReq, user=Depends(current_user)) -> AuditResponse:
    """Audit the job's staged structure; optional, a build never waits for it."""
    try:
        return audit_api.run(_get_job(user, jid), req.ph)
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/audit")
def get_audit(jid: str, user=Depends(current_user)) -> AuditResponse:
    try:
        return audit_api.view(_get_job(user, jid))
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs/{jid}/audit/decisions")
def post_audit_decisions(jid: str, req: DecisionsReq, user=Depends(current_user)) -> AuditResponse:
    try:
        return audit_api.decide(_get_job(user, jid), req.decisions)
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/structure")
def get_structure(jid: str, user=Depends(current_user)):
    """The structure an inspection read, for the 3D editor: {format, text}. Only inspection jobs, only up to 8 MB."""
    try:
        _need_advanced()
        d = _get_job(user, jid)
        if store.read_meta(d).get("kind") != "inspect":
            raise MdprepError("not_found", "Job not found.", 404)
        for f in sorted(d.iterdir()):
            if f.is_file() and f.suffix in (".cif", ".pdb") and f.stat().st_size <= 8 * 1024**2:
                if f.suffix == ".pdb":
                    return {"format": "pdb", "text": f.read_text(errors="replace")}
                try:  # the viewer and the build must agree on chain ids and numbers, so always hand out gemmi's PDB form
                    import gemmi

                    st = gemmi.read_structure(str(f))
                    while len(st) > 1:
                        del st[1]
                    return {"format": "pdb", "text": st.make_pdb_string()}
                except Exception:  # noqa: BLE001 - an unreadable structure simply has no preview
                    break
        raise MdprepError("not_found", "The structure is not available on this server.", 404)
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/recipe")
def get_recipe(jid: str, user=Depends(current_user)):
    """The choices that built this system, as JSON that can be loaded back into the form."""
    try:
        _need_advanced()
        d = _get_job(user, jid)
        meta = store.read_meta(d)
        p = d / "run" / "recipe.json"
        spec = json.loads(p.read_text()) if p.exists() else {}
        keep = ("pdb_id", "ligand", "ligand_smiles", "chains", "ph", "buffer", "salt", "temperature", "prod_ns", "strip_glycans")
        return {"request": {k: meta.get("params", {}).get(k) for k in keep}, "advanced": spec}
    except MdprepError as e:
        raise _err(e) from None


def _get_job(user, jid: str) -> Path:
    d = store.job_dir(_owner(user), jid)
    if d is None:
        raise MdprepError("not_found", "Job not found.", 404)
    return d


@router.get("/jobs/{jid}")
def get_job(jid: str, user=Depends(current_user)):
    try:
        return _public(store.read_meta(_get_job(user, jid)))
    except MdprepError as e:
        raise _err(e) from None


@router.delete("/jobs/{jid}", status_code=204)
def delete_job(jid: str, user=Depends(current_user)):
    """Delete the job, its uploaded results and the analysis/viewer jobs made from it. 409 while anything is running."""
    try:
        store.delete_job(_owner(user), jid)
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/bundle")
def get_bundle(jid: str, format: Literal[exports.FORMATS] = "gromacs", user=Depends(current_user)):
    """Zip of the prepared inputs for one engine. GROMACS: topology, coordinates, .mdp files, index groups, run.sh,
    CHANGELOG.md; Amber and OpenMM: their own folder plus CHANGELOG.md."""
    try:
        d = _get_job(user, jid)
        meta = store.read_meta(d)
        if meta["kind"] != "prepare" or meta["state"] != "done":
            raise MdprepError("not_ready", "The bundle is not ready.", 409)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            run = d / "run"
            root = run if format == "gromacs" else run / format
            if not root.is_dir():
                raise MdprepError("not_found", f"This job has no {format} files; prepare it again.", 404)
            for f in sorted(root.iterdir()):
                if (
                    f.is_file()
                    and f.name not in RESULT_FILES
                    and not f.name.endswith(".part")
                    and f.stat().st_size < 200 * 1024**2
                ):
                    z.write(f, f.name)
            if format != "gromacs" and (run / "CHANGELOG.md").is_file():
                z.write(run / "CHANGELOG.md", "CHANGELOG.md")
        return Response(
            buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="metis_mdprep_{format}.zip"'},
        )
    except MdprepError as e:
        raise _err(e) from None


@router.put("/jobs/{jid}/results/{name}", status_code=204)
async def put_result(
    jid: str, name: Literal["prod.xtc", "prod.tpr", "em.gro"], request: Request, user=Depends(current_user)
):
    """Upload one simulation output (streamed to disk) so the analysis can read it."""
    try:
        d = _get_job(user, jid)
        if store.read_meta(d)["state"] != "done" or not (d / "run").is_dir():
            raise MdprepError("not_ready", "Prepare the system first.", 409)
        cap, owner = RESULT_FILES[name], _owner(user)
        target = d / "run" / name
        replaced = target.stat().st_size if target.is_file() else 0  # an overwrite frees the old file
        job_used = store.tree_bytes(d) - replaced
        user_used = store.user_bytes(owner) - replaced
        if user_used >= limits.MAX_USER_BYTES:
            raise MdprepError("storage_quota", "Your MD job storage limit is reached.", 429)
        # unique temp name: concurrent uploads of the same file never write to one .part; the rename is atomic
        tmp, n = d / "run" / f"{name}.{uuid.uuid4().hex}.part", 0
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    n += len(chunk)
                    if n > cap:
                        raise MdprepError("too_large", "Upload is too large.", 413)
                    if job_used + n > limits.MAX_JOB_BYTES:
                        raise MdprepError("job_too_large", "This job's storage limit is reached.", 413)
                    if user_used + n > limits.MAX_USER_BYTES:
                        raise MdprepError("storage_quota", "Your MD job storage limit is reached.", 429)
                    f.write(chunk)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)  # a rejected or dropped upload leaves no partial data
        return Response(status_code=204)
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/files")
def get_files(jid: str, user=Depends(current_user)):
    """Which simulation outputs the job has, and which the analysis needs."""
    try:
        d = _get_job(user, jid)
        return {
            "needed": list(RESULT_FILES),
            "present": [n for n in RESULT_FILES if (d / "run" / n).is_file()],
        }
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs/{jid}/analysis", status_code=202)
async def post_analysis(jid: str, req: AnalyzeReq, user=Depends(current_user)):
    try:
        _need(tools.ANALYSIS_NEEDS, "analyze")
        prep = _get_job(user, jid)
        missing = [n for n in RESULT_FILES if not (prep / "run" / n).is_file()]
        if missing:
            raise MdprepError("not_ready", "Upload these files first: " + ", ".join(missing) + ".", 409)
        owner = _owner(user)
        _quota(owner)
        if not runner.has_room():
            raise MdprepError("busy", "The preparation queue is full; try again later.", 503)
        aid, d = store.new_job(owner, "analyze", {"prep_job": jid, "max_frames": req.max_frames})
        try:
            runner.submit("analyze", d)
        except BaseException:
            _discard(d)
            raise
        return {"id": aid, "state": "queued"}
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/report")
def get_report(jid: str, user=Depends(current_user)):
    """Markdown report of a finished analysis job."""
    try:
        d = _get_job(user, jid)
        f = d / "analysis" / "report.md"
        if store.read_meta(d)["state"] != "done" or not f.is_file():
            raise MdprepError("not_ready", "The report is not ready.", 409)
        return Response(
            f.read_text(),
            media_type="text/markdown; charset=utf-8",
            headers={"X-Content-Type-Options": "nosniff"},
        )
    except MdprepError as e:
        raise _err(e) from None


FIGURES = ("01_ligand_pose.png", "02_protein.png", "03_interactions.png", "04_membrane.png")


def _done_dir(user, jid: str, kind: str) -> Path:
    d = _get_job(user, jid)
    meta = store.read_meta(d)
    if meta["kind"] != kind or meta["state"] != "done":
        raise MdprepError("not_ready", "The result is not ready.", 409)
    return d


@router.get("/jobs/{jid}/simulation")
def get_simulation(jid: str, user=Depends(current_user)):
    try:
        return simulation.status(_get_job(user, jid))
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs/{jid}/simulation", status_code=202)
def post_simulation(jid: str, user=Depends(current_user)):
    """Run the bundle's own run.sh on this server (off unless the operator sets METIS_MD_RUN=1)."""
    try:
        d = _get_job(user, jid)
        if store.read_meta(d)["state"] != "done" or store.read_meta(d)["kind"] != "prepare":
            raise MdprepError("not_ready", "Prepare the system first.", 409)
        simulation.start(d)
        return {"status": "running"}
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs/{jid}/simulation/stop")
def post_simulation_stop(jid: str, user=Depends(current_user)):
    try:
        simulation.stop(_get_job(user, jid))
        return {"status": "stopping"}
    except MdprepError as e:
        raise _err(e) from None


@router.post("/jobs/{jid}/viewer", status_code=202)
async def post_viewer(jid: str, user=Depends(current_user)):
    """Export a light trajectory (protein and ligand, no water) for the 3D view."""
    try:
        _need(tools.ANALYSIS_NEEDS, "viewer")
        prep = _get_job(user, jid)
        missing = [n for n in RESULT_FILES if not (prep / "run" / n).is_file()]
        if missing:
            raise MdprepError("not_ready", "Upload these files first: " + ", ".join(missing) + ".", 409)
        owner = _owner(user)
        _quota(owner)
        if not runner.has_room():
            raise MdprepError("busy", "The preparation queue is full; try again later.", 503)
        vid, d = store.new_job(owner, "viewer", {"prep_job": jid, "max_frames": 25})
        try:
            runner.submit("viewer", d)
        except BaseException:
            _discard(d)
            raise
        return {"id": vid, "state": "queued"}
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/viewer/info")
def get_viewer_info(jid: str, user=Depends(current_user)):
    try:
        return store.read_meta(_done_dir(user, jid, "viewer"))["result"]
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/viewer/traj.pdb")
def get_viewer_pdb(jid: str, user=Depends(current_user)):
    try:
        f = _done_dir(user, jid, "viewer") / "viewer" / "traj.pdb"
        return Response(
            f.read_bytes(), media_type="text/plain", headers={"X-Content-Type-Options": "nosniff"}
        )
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/report.json")
def get_report_json(jid: str, user=Depends(current_user)):
    try:
        d = _done_dir(user, jid, "analyze")
        return {
            "report": json.loads((d / "analysis" / "report.json").read_text()),
            "figures": [n for n in FIGURES if (d / "analysis" / n).is_file()],
        }
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/figures/{name}")
def get_figure(
    jid: str,
    name: Literal["01_ligand_pose.png", "02_protein.png", "03_interactions.png", "04_membrane.png"],
    user=Depends(current_user),
):
    try:
        f = _done_dir(user, jid, "analyze") / "analysis" / name
        if not f.is_file():
            raise MdprepError("not_found", "Figure not found.", 404)
        return Response(f.read_bytes(), media_type="image/png", headers={"X-Content-Type-Options": "nosniff"})
    except MdprepError as e:
        raise _err(e) from None


@router.get("/jobs/{jid}/report.zip")
def get_report_zip(jid: str, user=Depends(current_user)):
    try:
        d = _done_dir(user, jid, "analyze") / "analysis"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(d.glob("*")):
                if f.suffix in (".png", ".md", ".json"):
                    z.write(f, f.name)
        return Response(
            buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="metis_md_report.zip"'},
        )
    except MdprepError as e:
        raise _err(e) from None


@on_account_deleted
def _forget_user(app, uid) -> None:
    """DELETE /account/data: stop the user's simulations and remove their MD job folders (no content is logged)."""
    store.delete_owner(str(uid))
