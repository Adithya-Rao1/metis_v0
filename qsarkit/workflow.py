"""The whole modelling run: split, choose a model by grouped cross-validation, check it, and save everything needed to
reproduce and reuse it. Selection uses training data only; the test set is looked at once."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import platform
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import rdkit
import sklearn
from sklearn.base import clone

from . import __version__
from .conformal import SplitConformal
from .data import standardize_smiles
from .domain import ApplicabilityDomain
from .evaluate import bootstrap_ci, metrics, y_randomization
from .features import Featurizer
from .models import NAMES, tune
from .splits import cluster_groups, group_split, grouped_folds, random_split, scaffold_groups


@dataclass
class Config:
    features: str = "morgan"
    split: str = "scaffold"
    test_frac: float = 0.2
    models: tuple[str, ...] = ("mean", "ridge", "rf", "gbm", "svr")
    cv_folds: int = 5
    alpha: float = 0.1
    seed: int = 0
    randomization_runs: int = 20
    holdout: list[str] = field(default_factory=list)
    # Speed knobs (defaults reproduce the original behaviour). The hosted "fast" preset lowers them.
    rf_trees: int = 300
    bootstrap_n: int = 1000
    small_grids: bool = False
    n_jobs: int = -1


def _split(df: pd.DataFrame, cfg: Config):
    smiles = df["smiles"].tolist()
    if cfg.split == "random":
        groups = np.arange(len(df))
        tr, te = random_split(len(df), cfg.test_frac, cfg.seed)
    else:
        groups = scaffold_groups(smiles) if cfg.split == "scaffold" else cluster_groups(smiles)
        tr, te = group_split(groups, cfg.test_frac, cfg.seed)
    held = {standardize_smiles(s) for s in cfg.holdout}
    forced = np.array([i for i in tr if smiles[i] in held], dtype=int)
    if len(forced):
        tr = np.array([i for i in tr if i not in set(forced)], dtype=int)
        te = np.sort(np.concatenate([te, forced]))
    return groups, tr, te


def run(df: pd.DataFrame, cfg: Config, out: str | Path, curation: dict | None = None) -> dict:
    """`df` is the output of data.curate (columns smiles, y). Writes the run folder and returns the metrics dict."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    unknown = set(cfg.models) - set(NAMES)
    if unknown:
        raise ValueError(f"unknown models: {sorted(unknown)}")
    df = df.reset_index(drop=True)
    smiles, y = df["smiles"].to_numpy(), df["y"].to_numpy(float)
    groups, train, test = _split(df, cfg)
    fit_rel, cal_rel = group_split(groups[train], 0.2, cfg.seed)
    fit, cal = train[fit_rel], train[cal_rel]
    if len(cal) < 10:
        raise ValueError("too few molecules for calibration; supply more data")

    feat = Featurizer(cfg.features).fit(smiles[fit])
    X = {name: feat.transform(smiles[idx]) for name, idx in (("fit", fit), ("cal", cal), ("test", test))}
    n_groups = len(np.unique(groups[fit]))
    folds = grouped_folds(groups[fit], min(cfg.cv_folds, n_groups))

    table, fitted = [], {}
    for name in cfg.models:
        extra = {"n_estimators": cfg.rf_trees} if name == "rf" else {}
        model, cv_rmse = tune(
            name, X["fit"], y[fit], folds, cfg.seed, n_jobs=cfg.n_jobs, small=cfg.small_grids, **extra
        )
        pred = model.predict(X["test"])
        table.append({"model": name, "cv_rmse": cv_rmse, **{f"test_{k}": v for k, v in metrics(y[test], pred).items()}})
        fitted[name] = model
    best = min(table, key=lambda r: r["cv_rmse"])["model"]
    model = fitted[best]

    conf = SplitConformal(model, cfg.alpha).calibrate(X["cal"], y[cal])
    pred, lo, hi = conf.predict_interval(X["test"])
    ad = ApplicabilityDomain().fit(smiles[train])
    sim = ad.similarity(smiles[test])
    inside = sim >= ad.threshold
    resid = np.abs(y[test] - pred)

    result = {
        "version": __version__,
        "config": asdict(cfg),
        "curation": curation or {},
        "sizes": {"fit": len(fit), "calibration": len(cal), "test": len(test), "groups_fit": n_groups},
        "models": table,
        "best_model": best,
        "best_beats_mean_baseline": best != "mean",
        "test": metrics(y[test], pred),
        "test_ci95": {m: bootstrap_ci(y[test], pred, m, n=cfg.bootstrap_n, seed=cfg.seed) for m in ("rmse", "r2")},
        "y_randomization": y_randomization(
            lambda: clone(model), X["fit"], y[fit], X["test"], y[test], cfg.randomization_runs, cfg.seed
        ),
        "conformal": {
            "alpha": cfg.alpha,
            "half_width": conf.half_width,
            "test_coverage": conf.coverage(y[test], lo, hi),
            "nominal_coverage": 1 - cfg.alpha,
        },
        "domain": {
            "threshold": ad.threshold,
            "test_inside": int(inside.sum()),
            "test_outside": int((~inside).sum()),
            "mae_inside": float(resid[inside].mean()) if inside.any() else None,
            "mae_outside": float(resid[~inside].mean()) if (~inside).any() else None,
        },
        "environment": {
            "python": platform.python_version(),
            "rdkit": rdkit.__version__,
            "sklearn": sklearn.__version__,
        },
    }
    joblib.dump(
        {"featurizer": feat, "model": model, "conformal": conf, "domain": ad, "config": asdict(cfg)},
        out / "model.joblib",
    )
    os.chmod(out / "model.joblib", 0o600)  # owner only: `trusted_model_file` refuses group/world-writable files
    df.to_csv(out / "curated.csv", index=False)
    role = np.full(len(df), "", dtype=object)
    role[fit], role[cal], role[test] = "fit", "calibration", "test"
    pd.DataFrame({"smiles": smiles, "y": y, "role": role}).to_csv(out / "splits.csv", index=False)
    pd.DataFrame(
        {"smiles": smiles[test], "y": y[test], "pred": pred, "lo": lo, "hi": hi, "similarity": sim, "in_domain": inside}
    ).to_csv(out / "test_predictions.csv", index=False)
    (out / "metrics.json").write_text(json.dumps(result, indent=2))
    return result


class UntrustedModelError(RuntimeError):
    """The model file is not one this process may unpickle."""


def trusted_model_file(run_dir: str | Path, sha256: str | None = None) -> bytes:
    """Bytes of `<run_dir>/model.joblib` after checking that it is a file we may trust, or UntrustedModelError.

    A joblib file is a pickle: loading it executes whatever code it contains. So the file is only accepted when
    it is a regular file (not a symlink, not reached through a symlink in the run folder itself), owned by the
    current user and not writable by group or others. With `sha256` (recorded when the model was written) the
    bytes must also match that digest; the digest is checked on the same bytes that are then unpickled, so the
    file cannot be swapped in between. Callers that handle user-supplied data must pass the digest."""
    run = Path(run_dir)
    f = run / "model.joblib"
    try:
        if run.is_symlink() or f.is_symlink():
            raise UntrustedModelError("model path is a symlink")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(f, flags)
    except OSError:
        raise UntrustedModelError("model file cannot be opened") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UntrustedModelError("model file is not a regular file")
        if hasattr(os, "getuid") and (st.st_uid != os.getuid() or st.st_mode & 0o022):
            raise UntrustedModelError("model file has the wrong owner or permissions")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read()
    finally:
        if fd != -1:
            os.close(fd)
    if sha256 is not None and not hmac.compare_digest(hashlib.sha256(data).hexdigest(), sha256.lower()):
        raise UntrustedModelError("model file does not match its recorded digest")
    return data


def load(path: str | Path, sha256: str | None = None) -> dict:
    """Load a saved run. Only for files this program wrote: see `trusted_model_file`. The CLI passes no digest (you
    load your own runs); the Metis service always passes one and never calls this on anything a user supplied."""
    return joblib.load(io.BytesIO(trusted_model_file(path, sha256)))


def predict(path: str | Path, smiles, sha256: str | None = None) -> pd.DataFrame:
    """Predictions with a conformal interval, similarity to the training set, nearest training structure, domain flag."""
    b = load(path, sha256)
    std = [standardize_smiles(s) for s in smiles]
    ok = [s is not None for s in std]
    rows = pd.DataFrame({"input": list(smiles), "smiles": std})
    for c in ("pred", "lo", "hi", "similarity"):  # present even when no input could be read
        rows[c] = np.nan
    rows["in_domain"] = pd.Series([None] * len(rows), dtype=object)
    rows["nearest_training"] = pd.Series([None] * len(rows), dtype=object)
    rows["nearest_similarity"] = np.nan  # Tanimoto similarity to the single most similar training structure
    good = [s for s in std if s is not None]
    if good:
        X = b["featurizer"].transform(good)
        p, lo, hi = b["conformal"].predict_interval(X)
        ad = b["domain"]
        sim = ad.similarity(good)
        all_sims = [ad.similarities(s) for s in good]
        nearest = [ad.train_smiles[int(np.argmax(v))] for v in all_sims]
        rows.loc[ok, ["pred", "lo", "hi", "similarity", "nearest_similarity"]] = np.column_stack(
            [p, lo, hi, sim, [float(v.max()) for v in all_sims]]
        )
        rows.loc[ok, "in_domain"] = sim >= ad.threshold
        rows.loc[ok, "nearest_training"] = nearest
    return rows
