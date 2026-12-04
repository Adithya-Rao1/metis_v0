"""Metrics, bootstrap intervals and the y-randomization check."""

from __future__ import annotations

import numpy as np
from scipy.stats import pearsonr, spearmanr


def metrics(y, p) -> dict:
    y, p = np.asarray(y, float), np.asarray(p, float)
    resid = y - p
    ss_tot = float(((y - y.mean()) ** 2).sum())
    const = np.ptp(p) == 0 or np.ptp(y) == 0
    return {
        "n": int(len(y)),
        "rmse": float(np.sqrt(np.mean(resid**2))),
        "mae": float(np.mean(np.abs(resid))),
        "r2": float(1 - (resid**2).sum() / ss_tot) if ss_tot > 0 else float("nan"),
        "pearson": float("nan") if const else float(pearsonr(y, p)[0]),
        "spearman": float("nan") if const else float(spearmanr(y, p)[0]),
    }


def bootstrap_ci(y, p, metric: str = "rmse", n: int = 1000, seed: int = 0, level: float = 0.95) -> tuple[float, float]:
    y, p = np.asarray(y, float), np.asarray(p, float)
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        i = rng.integers(0, len(y), len(y))
        vals.append(metrics(y[i], p[i])[metric])
    lo, hi = np.nanquantile(vals, [(1 - level) / 2, 1 - (1 - level) / 2])
    return float(lo), float(hi)


def out_of_fold(make, X, y, folds) -> np.ndarray:
    pred = np.full(len(y), np.nan)
    for a, b in folds:
        pred[b] = make().fit(X[a], y[a]).predict(X[b])
    return pred


def y_randomization(make, X_tr, y_tr, X_te, y_te, n: int = 20, seed: int = 0) -> dict:
    """Refit on shuffled training labels. A model that learns real structure-activity signal must do far worse here."""
    rng = np.random.default_rng(seed)
    runs = [metrics(y_te, make().fit(X_tr, rng.permutation(y_tr)).predict(X_te)) for _ in range(n)]
    rmse = np.array([r["rmse"] for r in runs])
    r2 = np.array([r["r2"] for r in runs])
    return {
        "n_runs": n,
        "rmse_mean": float(rmse.mean()),
        "rmse_min": float(rmse.min()),
        "r2_mean": float(r2.mean()),
        "r2_max": float(r2.max()),
    }
