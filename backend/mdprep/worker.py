"""Child process for one MD job. argv: <op> <job_dir>. Parameters come from <job_dir>/meta.json, never from argv.

Ops: inspect (read an uploaded structure and describe it), prepare (build the GROMACS bundle), analyze (report on a
finished trajectory). Failures are written to meta.json as fixed codes; exception text is never stored, because it can
contain structure content."""

import json
import os
import shutil
import sys
import traceback
from dataclasses import asdict
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _limits() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        fsize = int(os.environ.get("METIS_MD_FSIZE", str(4 * 1024**3)))
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        if sys.platform.startswith("linux"):
            mem = int(os.environ.get("METIS_MD_MEM", str(8 * 1024**3)))
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    except Exception:  # noqa: BLE001 - limits are best effort
        return


def _finish(d: Path, state: str, **fields) -> None:
    from backend.mdprep import store

    store.update_meta(d, state=state, **fields)


def _inspect(d: Path, p: dict) -> dict:
    from backend.mdprep.fetch import fetch_entry
    from backend.mdprep.inspect import inspect, load

    src = (
        d / "input.cif"
        if (d / "input.cif").exists()
        else (d / "input.pdb" if (d / "input.pdb").exists() else None)
    )
    pid = (p.get("pdb_id") or "").upper()
    if src is None:
        src = fetch_entry(pid, d)
    rep = inspect(load(src), pid or src.stem.upper(), bool(p.get("strip_glycans", False)))
    (d / "inspection.md").write_text(rep.to_markdown())
    return {
        "ok": rep.ok,
        "markdown": rep.to_markdown(),
        "sections": rep.sections(),
        "blockers": [list(b) for b in rep.blockers],
        "ligands": sorted({site.resname for site in rep.ligands}),
        "chains": sorted(rep.protein_chains),
    }


def _prepare(d: Path, p: dict) -> dict:
    from backend.mdprep.forcefields import DEFAULT_LIGAND, DEFAULT_PROTEIN, DEFAULT_WATER
    from backend.mdprep.prepare import Options, Refused, prepare

    out = d / "run"
    out.mkdir(parents=True, exist_ok=True)
    for f in d.glob("comp_*.cif"):  # ligand definitions staged by the API host
        shutil.copy(f, out / f.name[len("comp_") :])
    src = next((str(d / n) for n in ("input.cif", "input.pdb") if (d / n).exists()), (p.get("pdb_id") or ""))
    opts = Options(
        source=src,
        out=out,
        ligand=p.get("ligand"),
        ligand_smiles=p.get("ligand_smiles"),
        chains=p.get("chains"),
        ph=float(p.get("ph", 7.0)),
        membrane=bool(p.get("membrane", False)),
        buffer=float(p.get("buffer", 12.0)),
        salt=float(p.get("salt", 0.15)),
        temperature=float(p.get("temperature", 303.15)),
        prod_ns=float(p.get("prod_ns", 100.0)),
        strip_glycans=bool(p.get("strip_glycans", False)),
        protein_ff=p.get("protein_ff") or DEFAULT_PROTEIN,
        water_model=p.get("water_model") or DEFAULT_WATER,
        ligand_ff=p.get("ligand_ff") or DEFAULT_LIGAND,
        cache_dir=d.parent / "_bilayer_cache",
    )
    from backend.mdprep import adv_prep
    from backend.mdprep.advanced import spec_from_json
    from backend.mdprep.audit import api as audit_api

    opts.advanced = spec_from_json(p.get("advanced"))
    opts.audit, opts.audit_stale = audit_api.fresh_report(d, opts.ph)
    try:
        log = prepare(opts)
    except (Refused, adv_prep.AdvError) as e:
        return {"refused": str(e)}
    return {"changelog": log.to_markdown(), "entries": [asdict(e) for e in log.entries]}


def _analyze(d: Path, p: dict) -> dict:
    from backend.mdprep import store
    from backend.mdprep.errors import MdprepError
    from backend.mdprep.report import analyze, to_markdown, verdict

    prep = d.parent / p["prep_job"]
    if not store.is_job_id(p["prep_job"]) or not (prep / "run").is_dir():
        raise MdprepError("not_found", "Preparation job not found.", 404)
    out = d / "analysis"
    out.mkdir(exist_ok=True)
    rep = analyze(prep / "run", out, int(p.get("max_frames", 600)))
    rep["verdict"] = verdict(rep)
    (out / "report.json").write_text(json.dumps(rep, default=float))
    (out / "report.md").write_text(to_markdown(rep))
    return {"report": "analysis/report.md"}


def _viewer(d: Path, p: dict) -> dict:
    from backend.mdprep import store
    from backend.mdprep.errors import MdprepError
    from backend.mdprep.viewer import export

    prep = d.parent / p["prep_job"]
    if not store.is_job_id(p["prep_job"]) or not (prep / "run").is_dir():
        raise MdprepError("not_found", "Preparation job not found.", 404)
    return export(prep / "run", d / "viewer", int(p.get("max_frames", 25)))


def _advinspect(d: Path, p: dict) -> dict:
    from backend.mdprep import advinspect

    return advinspect.run(d, p)


OPS = {"inspect": _inspect, "prepare": _prepare, "analyze": _analyze, "viewer": _viewer, "advinspect": _advinspect}


def main() -> None:
    _limits()
    sys.path.insert(0, ROOT)
    op, d = sys.argv[1], Path(sys.argv[2])
    from backend.mdprep import store
    from backend.mdprep.errors import MdprepError

    try:
        meta = store.update_meta(d, state="running", started=__import__("time").time())
        result = OPS[op](d, meta["params"])
        _finish(
            d,
            "failed" if "refused" in result else "done",
            result=result,
            **({"error_code": "refused"} if "refused" in result else {}),
        )
    except MdprepError as e:
        _finish(d, "failed", error_code=e.code, error=e.message)
    except MemoryError:
        _finish(d, "failed", error_code="limit", error="Resource limit exceeded.")
    except Exception:  # noqa: BLE001 - never store exception text
        if os.environ.get("METIS_MD_DEBUG") == "1":
            (d / "traceback.txt").write_text(traceback.format_exc())
        _finish(d, "failed", error_code="job_failed", error="The job failed on this input.")


if __name__ == "__main__":
    main()
