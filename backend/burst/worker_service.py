"""The worker VM's service. Authenticated by signed requests (signing.py); holds no database access, session secret or
user data. Routes: GET /health, POST /v1/predict, POST /v1/mdprep/{op}, POST /v1/qsar/{op}, POST /v1/dockprep/{op}, DELETE /v1/mdprep/{job id}. Everything else is 404.

Uploads are streamed to disk, hashed and size-capped, and the signature is checked BEFORE the body is read. Job folders
live under the work root only for the run and are deleted when the response has been sent; `sweep` removes leftovers.
Nothing from a request body (SMILES, structures) is logged; errors carry fixed codes."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from . import signing, tarsafe

log = logging.getLogger("metis.burst.worker")
OPS = {"mdprep": ("inspect", "prepare", "analyze", "viewer", "advinspect"), "qsar": ("train", "predict")}
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
ENDPOINT = re.compile(r"^[a-z0-9_]{1,40}$")
ENSEMBLE_NS = (3, 5, 10, 20)
MAX_JSON_BYTES = 64 * 1024
MAX_SMILES = 2000
MAX_JOB_BYTES = 4 * 1024**3
DOCK_OPS = ("ligand", "protein", "sites")
MAX_DOCK_BYTES = 24 * 1024 * 1024  # the API's own request cap is 22 MiB
SWEEP_AFTER_S = 4 * 3600  # longer than the longest job timeout (3 h)


def _fail(status: int, code: str) -> HTTPException:
    return HTTPException(status, {"code": code})


def sweep(work_root: Path, max_age_s: float = SWEEP_AFTER_S, now: float | None = None) -> int:
    """Remove job folders and upload scratch files older than `max_age_s`. Returns how many were removed."""
    now = now if now is not None else time.time()
    n = 0
    if not work_root.is_dir():
        return 0
    for p in work_root.iterdir():
        try:
            if now - p.stat().st_mtime > max_age_s:
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
                n += 1
        except OSError:
            continue
    return n


def create_worker_app(
    secret: bytes,
    registry=None,
    md_run: Callable[[str, Path], None] | None = None,
    work_root: Path | str | None = None,
    md_slots: int = 2,
    max_job_bytes: int = MAX_JOB_BYTES,
    qsar_run: Callable[[str, Path], None] | None = None,
    dock_run: Callable[[str, dict], dict] | None = None,
    cancel_run: Callable[[Path], None] | None = None,
) -> FastAPI:
    """`registry` has `predict(endpoint, smiles, n)` (default: the registry in admet/registry); `md_run(op, folder)` runs one
    MD op in place (default: backend.mdprep.runner._run_local, the same code the API host runs when burst is off)."""
    root = Path(
        work_root or os.environ.get("METIS_BURST_WORK_ROOT") or Path(tempfile.gettempdir()) / "metis_burst"
    )
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    nonces = signing.NonceCache()
    slots = threading.BoundedSemaphore(md_slots)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    state = {"registry": registry}

    def _auth(request: Request) -> str:
        reason = signing.verify(secret, request.method, request.url.path, request.headers, nonces)
        if reason is not None:
            raise _fail(401, reason)
        return request.headers[signing.H_SHA]

    def _registry():
        if state["registry"] is None:
            from admet.registry import get_registry

            state["registry"] = get_registry()
        return state["registry"]

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/v1/predict")
    async def predict(request: Request) -> Response:
        claimed = _auth(request)
        if int(request.headers.get("content-length", "0") or 0) > MAX_JSON_BYTES:
            raise _fail(413, "too_large")
        body = await request.body()
        if len(body) > MAX_JSON_BYTES or signing.body_sha256(body) != claimed:
            raise _fail(400, "bad_body")
        import json

        try:
            req = json.loads(body)
            endpoint, smiles, n = req["endpoint"], req["smiles"], int(req["ensemble_n"])
        except (ValueError, KeyError, TypeError):
            raise _fail(400, "bad_request") from None
        if not (
            isinstance(endpoint, str)
            and ENDPOINT.match(endpoint)
            and isinstance(smiles, str)
            and 0 < len(smiles) <= MAX_SMILES
            and n in ENSEMBLE_NS
        ):
            raise _fail(422, "bad_request")
        from fastapi.concurrency import run_in_threadpool

        try:
            detail = await run_in_threadpool(_registry().predict, endpoint, smiles, n)
        except Exception as exc:  # noqa: BLE001 - class name only: messages can carry structure content
            if type(exc).__name__ == "NotTrained":
                raise _fail(404, "not_trained") from None
            log.error("worker predict failed (%s)", type(exc).__name__)
            raise _fail(500, "predict_failed") from None
        payload = json.dumps(detail.model_dump(mode="json")).encode()
        return Response(
            payload,
            media_type="application/json",
            headers=signing.sign(secret, "RESPONSE", request.url.path, signing.body_sha256(payload)),
        )

    @app.post("/v1/mdprep/{op}")
    async def mdprep(op: str, request: Request):
        return await folder_job("mdprep", op, request)

    @app.post("/v1/qsar/{op}")
    async def qsar(op: str, request: Request):
        return await folder_job("qsar", op, request)

    @app.post("/v1/dockprep/{op}")
    async def dockprep(op: str, request: Request) -> Response:
        claimed = _auth(request)
        if op not in DOCK_OPS:
            raise _fail(422, "bad_request")
        if int(request.headers.get("content-length", "0") or 0) > MAX_DOCK_BYTES:
            raise _fail(413, "too_large")
        body = await request.body()
        if len(body) > MAX_DOCK_BYTES or signing.body_sha256(body) != claimed:
            raise _fail(400, "bad_body")
        import json

        try:
            payload = json.loads(body)
        except ValueError:
            raise _fail(400, "bad_request") from None
        if not isinstance(payload, dict):
            raise _fail(422, "bad_request")
        from fastapi.concurrency import run_in_threadpool

        run = dock_run or _default_dock_run()
        try:
            msg = {"ok": await run_in_threadpool(run, op, payload)}
        except Exception as exc:  # noqa: BLE001 - DockprepError carries a fixed code; anything else is reduced to one
            if hasattr(exc, "to_dict"):
                msg = {"error": exc.to_dict()}
            else:
                log.error("worker dockprep %s failed (%s)", op, type(exc).__name__)
                raise _fail(500, "job_failed") from None
        out = json.dumps(msg).encode()
        return Response(
            out,
            media_type="application/json",
            headers=signing.sign(secret, "RESPONSE", request.url.path, signing.body_sha256(out)),
        )

    async def folder_job(kind: str, op: str, request: Request):
        claimed = _auth(request)
        jid = request.headers.get("x-metis-job", "")
        if op not in OPS[kind] or not JOB_ID.match(jid):
            raise _fail(422, "bad_request")
        sweep(root)
        upload = root / f"{uuid.uuid4().hex}.upload"
        folder = root / jid
        h, size = hashlib.sha256(), 0
        try:
            with open(upload, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_job_bytes:
                        raise _fail(413, "too_large")
                    h.update(chunk)
                    f.write(chunk)
            if h.hexdigest() != claimed:
                raise _fail(400, "bad_body")
            if folder.exists():
                raise _fail(409, "exists")
            folder.mkdir()
            try:
                tarsafe.extract_safe(upload, folder, max_job_bytes)
            except (tarsafe.UnsafeArchive, OSError):
                shutil.rmtree(folder, ignore_errors=True)
                raise _fail(422, "bad_archive") from None
        finally:
            upload.unlink(missing_ok=True)
        if not slots.acquire(blocking=False):
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(503, {"code": "busy"}, headers={"Retry-After": "30"})
        out = root / f"{uuid.uuid4().hex}.result"
        try:
            before = tarsafe.snapshot(folder)
            from fastapi.concurrency import run_in_threadpool

            run = (md_run or _default_md_run()) if kind == "mdprep" else (qsar_run or _default_qsar_run())
            await run_in_threadpool(run, op, folder)
            after = tarsafe.snapshot(folder)
            changed = {k for k, v in after.items() if before.get(k) != v}
            tarsafe.pack_dir(folder, out, only=changed)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - class name only
            log.error("worker %s %s failed (%s)", kind, op, type(exc).__name__)
            shutil.rmtree(folder, ignore_errors=True)
            out.unlink(missing_ok=True)
            raise _fail(500, "job_failed") from None
        finally:
            slots.release()
        sha = _file_sha(out)

        def cleanup() -> None:
            shutil.rmtree(folder, ignore_errors=True)
            out.unlink(missing_ok=True)

        return FileResponse(
            out,
            media_type="application/x-tar",
            headers=signing.sign(secret, "RESPONSE", request.url.path, sha),
            background=BackgroundTask(cleanup),
        )

    @app.delete("/v1/mdprep/{jid}", status_code=204)
    async def purge(jid: str, request: Request) -> None:
        claimed = _auth(request)
        if not JOB_ID.match(jid) or claimed != signing.body_sha256(b""):
            raise _fail(422, "bad_request")
        folder = root / jid
        if folder.is_dir():
            # stop a job still running in this folder before its files go (QSAR registers its child by folder)
            with contextlib.suppress(Exception):
                (cancel_run or _default_cancel())(folder)
        shutil.rmtree(folder, ignore_errors=True)

    return app


def _file_sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _default_md_run() -> Callable[[str, Path], None]:
    from backend.mdprep.runner import _run_local

    return _run_local  # never the dispatcher: the worker must not send its own jobs anywhere


def _default_qsar_run() -> Callable[[str, Path], None]:
    from backend.qsar.runner import run_local

    return run_local


def _default_dock_run() -> Callable[[str, dict], dict]:
    from backend.dockprep.sandbox import run_local

    return run_local


def _default_cancel() -> Callable[[Path], None]:
    from backend.qsar.runner import cancel

    return cancel
