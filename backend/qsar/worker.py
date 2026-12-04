"""Child process for one QSAR job. argv: train | predict. The cwd is the job folder; parameters come from its
meta.json (train) or stdin (predict), never from argv.

Runs with `python -I`, an environment that holds no secrets, rlimits (address space, CPU time, file size, no core
dumps) and Python-level network access disabled. The uploaded table is only ever read as CSV text. The fitted model is
written here (the only place that ever creates `model.joblib`) and its SHA-256 recorded in meta.json; `predict`
unpickles it only through qsarkit's checked loader with that digest (see backend/qsar/trust.py).

Failures are written to meta.json as fixed codes; exception text is never stored, because it can contain user data."""

import hashlib
import json
import math
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _limits() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        fsize = int(os.environ.get("METIS_QSAR_FSIZE", str(400 * 1024**2)))
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        cpu = int(os.environ.get("METIS_QSAR_CPU", "700"))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
        if sys.platform.startswith("linux"):
            mem = int(os.environ.get("METIS_QSAR_MEM", str(6 * 1024**3)))
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    except Exception:  # noqa: BLE001 - limits are best effort
        return


def _block_network() -> None:
    """Defence in depth: this child never needs the network (a ChEMBL download happens in the parent, before it
    starts), so socket creation and name lookups fail. It stops accidental and simple malicious use from Python
    code; it is not a kernel-level guarantee (a native extension could still open a socket)."""
    import socket

    def _no(*_a, **_k):
        raise OSError("network access is disabled in this process")

    for owner, name in (
        (socket.socket, "connect"),
        (socket.socket, "connect_ex"),
        (socket, "create_connection"),
        (socket, "getaddrinfo"),
        (socket, "gethostbyname"),
    ):
        setattr(owner, name, _no)


class JobError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _clean(x):
    """JSON-safe copy: NaN and infinities become null (strict JSON; the API sends this object to browsers)."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def _read_table(d: Path, params: dict):
    import numpy as np
    import pandas as pd

    from backend.qsar import limits
    from qsarkit.data import curate

    chembl = params["source"] == "chembl"
    path = d / ("raw.csv" if chembl else "input.csv")
    try:
        df = pd.read_csv(
            path, dtype=str, keep_default_na=False, nrows=max(limits.MAX_ROWS, limits.FETCH_ROWS) + 1
        )
    except Exception:  # noqa: BLE001
        raise JobError("bad_csv", "The table could not be read.") from None
    if len(df) > max(limits.MAX_ROWS, limits.FETCH_ROWS):
        raise JobError("too_large", "The table has too many rows.")
    if chembl:
        return curate(
            df,
            smiles_col="canonical_smiles",
            value_col="standard_value",
            unit_col="standard_units",
            relation_col="standard_relation",
            id_col="molecule_chembl_id",
        )
    unit = params["value_unit"]
    if unit in (
        "nM",
        "uM",
    ):  # always converted to pActivity = -log10(molar); log_transform only matters for "raw"
        return curate(df, smiles_col="smiles", value_col="value", unit=unit)
    v = pd.to_numeric(df["value"], errors="coerce")
    with np.errstate(divide="ignore", invalid="ignore"):
        df["y"] = -np.log10(v.where(v > 0)) if params.get("log_transform") else v
    return curate(df, smiles_col="smiles", value_col="value", pactivity_col="y")


def _curation_steps(rep: dict) -> list[dict]:
    steps = [
        (
            "Unreadable structure, or fewer than 5 or more than 100 heavy atoms",
            rep.get("unreadable_or_out_of_size_range", 0),
        ),
        ("Censored measurement (relation other than =)", rep.get("censored_removed", 0)),
        ("Missing, non-numeric or non-positive value", rep.get("missing_or_nonpositive_value", 0)),
        (
            "Replicate measurements merged into one value per structure",
            rep["rows_after_cleaning"] - rep["unique_structures"],
        ),
    ]
    return [{"step": s, "removed": int(n)} for s, n in steps]


def _warnings(m: dict, rep: dict, beats: bool, fetch: dict | None) -> list[str]:
    w = []
    if not beats:
        w.append(
            "The model did not beat the mean-value baseline on the test set; this data does not support a useful model."
        )
    if m["sizes"]["test"] < 30:
        w.append(f"The test set has only {m['sizes']['test']} structures; the metrics are uncertain.")
    if m["y_randomization"]["r2_max"] > 0.2:
        w.append("Some shuffled-label fits scored well; treat the apparent skill with caution.")
    cf = m["conformal"]
    if cf["test_coverage"] < cf["nominal_coverage"] - 0.05:
        w.append(
            "Interval coverage on the test set is below nominal; the intervals are optimistic for this split."
        )
    if m["domain"]["test_outside"] > m["domain"]["test_inside"]:
        w.append(
            "Most test structures are outside the applicability domain: the split asks the model to extrapolate."
        )
    if rep.get("structures_flagged_noisy"):
        w.append(
            f"{rep['structures_flagged_noisy']} structures have replicate measurements spanning more than 1 log unit."
        )
    if rep["y_min"] < -2 or rep["y_max"] > 14:
        w.append("The converted values span an unusual range; check the unit and log-transform settings.")
    if fetch and fetch.get("truncated"):
        w.append(
            "The ChEMBL target has more records than the download limit; only the first records were used."
        )
    return w


def _train(d: Path) -> None:
    import numpy as np  # noqa: F401 - imported early so a missing dependency fails before any work

    from backend.qsar import limits, presets, store
    from qsarkit.report import make_report
    from qsarkit.workflow import run

    meta = store.update_meta(d, state="running", stage="curating", started=time.time())
    params = meta["params"]
    fetch = meta.get("fetch")
    attribution = meta.get("attribution")
    df, rep = _read_table(d, params)
    if len(df) < limits.MIN_STRUCTURES:
        raise JobError(
            "too_few",
            f"Only {len(df)} usable structures remain after curation; at least {limits.MIN_STRUCTURES} are needed.",
        )
    if params["split"] == "cluster" and len(df) > limits.CLUSTER_MAX_STRUCTURES:
        raise JobError(
            "too_large",
            f"The cluster split supports at most {limits.CLUSTER_MAX_STRUCTURES} structures; use the scaffold split.",
        )
    store.update_meta(d, stage="training")
    cfg = presets.config(params["preset"], params["split"], int(os.environ.get("METIS_QSAR_THREADS", "2")))
    out = d / "run"
    m = run(df[["smiles", "y"]], cfg, out, curation=rep)
    store.update_meta(d, stage="reporting")
    make_report(out, attribution)
    sha = hashlib.sha256((out / "model.joblib").read_bytes()).hexdigest()
    by_model = {r["model"]: r for r in m["models"]}
    base = by_model["mean"]["test_rmse"]
    best = by_model[m["best_model"]]
    beats = m["best_model"] != "mean" and best["test_rmse"] < base
    yr = m["y_randomization"]
    result = {
        "n_train": m["sizes"]["fit"] + m["sizes"]["calibration"],
        "n_test": m["sizes"]["test"],
        "best_model": m["best_model"],
        "metrics": {
            "rmse": m["test"]["rmse"],
            "r2": m["test"]["r2"],
            "baseline_rmse": base,
            "y_random_r2": yr["r2_mean"],
        },
        "beats_baseline": bool(beats),
        "coverage": m["conformal"]["test_coverage"],
        "domain_threshold": m["domain"]["threshold"],
        "curation": _curation_steps(rep),
        "attribution": attribution,
        "warnings": _warnings(m, rep, beats, fetch),
    }
    store.update_meta(d, state="done", stage="done", result=_clean(result), model_sha256=sha, n_rows=len(df))


def _predict(d: Path) -> None:
    from backend.qsar import limits, store, trust
    from qsarkit.workflow import UntrustedModelError, predict

    req = json.loads(sys.stdin.read(limits.MAX_PREDICT_SMILES * (limits.MAX_SMILES_LEN + 10) + 100))
    smiles = req["smiles"]
    if (
        not isinstance(smiles, list)
        or not 1 <= len(smiles) <= limits.MAX_PREDICT_SMILES
        or not all(isinstance(s, str) and len(s) <= limits.MAX_SMILES_LEN for s in smiles)
    ):
        raise JobError("bad_request", "Between 1 and 50 SMILES of at most 400 characters are needed.")
    meta = store.read_meta(d)
    sha = trust.model_digest(meta)
    try:
        rows = predict(d / "run", smiles, sha)
    except UntrustedModelError:
        raise JobError("not_ready", "The model is not available.") from None
    out = []
    for r in rows.itertuples():
        if r.smiles is None or (isinstance(r.smiles, float) and math.isnan(r.smiles)):
            out.append(
                {
                    "smiles": r.input,
                    "canonical": None,
                    "prediction": None,
                    "lower": None,
                    "upper": None,
                    "in_domain": False,
                    "nearest_similarity": None,
                    "note": "Could not be read as a structure of 5 to 100 heavy atoms.",
                }
            )
            continue
        inside = bool(r.in_domain)
        out.append(
            {
                "smiles": r.input,
                "canonical": r.smiles,
                "prediction": float(r.pred),
                "lower": float(r.lo),
                "upper": float(r.hi),
                "in_domain": inside,
                "nearest_similarity": float(r.nearest_similarity),
                "note": None
                if inside
                else "Outside the applicability domain: this structure is less similar to the training data than the "
                "model's threshold, so the interval may not hold.",
            }
        )
    print("METIS_RESULT:" + json.dumps({"ok": _clean(out)}))


def main() -> None:
    _limits()
    _block_network()
    sys.path.insert(0, ROOT)
    op, d = sys.argv[1], Path(os.getcwd())
    from backend.qsar import store

    try:
        if op == "train":
            _train(d)
        elif op == "predict":
            try:
                _predict(d)
            except JobError as e:
                print(
                    "METIS_RESULT:"
                    + json.dumps({"error": {"code": e.code, "message": e.message, "status": 422}})
                )
            except Exception:  # noqa: BLE001 - never echo exception text
                print(
                    "METIS_RESULT:"
                    + json.dumps(
                        {
                            "error": {
                                "code": "predict_failed",
                                "message": "The prediction failed.",
                                "status": 422,
                            }
                        }
                    )
                )
    except JobError as e:
        store.update_meta(d, state="failed", error_code=e.code, error=e.message)
    except MemoryError:
        store.update_meta(d, state="failed", error_code="limit", error="Resource limit exceeded.")
    except ValueError as e:
        # the toolkit's own fixed messages about too little data; anything else may carry user text and is not kept
        msg = str(e)
        if "too few molecules" in msg or "at least two groups" in msg:
            store.update_meta(
                d,
                state="failed",
                error_code="too_few",
                error="Too few structures or distinct scaffolds to split, calibrate and test a model; try the cluster split or add data.",
            )
        else:
            _generic_failure(d)
    except Exception:  # noqa: BLE001 - never store exception text
        _generic_failure(d)


def _generic_failure(d: Path) -> None:
    from backend.qsar import store

    if os.environ.get("METIS_QSAR_DEBUG") == "1":
        (d / "traceback.txt").write_text(traceback.format_exc())
    store.update_meta(d, state="failed", error_code="job_failed", error="The job failed on this input.")


if __name__ == "__main__":
    main()
