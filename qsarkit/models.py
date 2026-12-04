"""Regression models behind one interface, with small hyperparameter grids searched by grouped cross-validation."""

from __future__ import annotations

import numpy as np
from sklearn.cross_decomposition import PLSRegression
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.model_selection import GridSearchCV
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVR


class PLS(PLSRegression):
    def predict(self, X, copy=True):
        return np.asarray(super().predict(X, copy=copy)).ravel()


def make_model(name: str, seed: int = 0, n_jobs: int = -1, **params):
    if name == "mean":
        return DummyRegressor(strategy="mean")
    if name == "ridge":
        return make_pipeline(StandardScaler(), Ridge(**{"alpha": 100.0, **params}))
    if name == "pls":
        return make_pipeline(StandardScaler(), PLS(**{"n_components": 5, **params}))
    if name == "svr":
        return make_pipeline(StandardScaler(), SVR(**{"C": 3.0, "epsilon": 0.1, **params}))
    if name == "rf":
        kw = {
            "n_estimators": 300,
            "max_features": "sqrt",
            "min_samples_leaf": 1,
            "n_jobs": n_jobs,
            "random_state": seed,
        }
        return RandomForestRegressor(**{**kw, **params})
    if name == "gbm":
        return HistGradientBoostingRegressor(**{"random_state": seed, **params})
    raise ValueError(f"unknown model {name!r}; choose from {NAMES}")


NAMES = ("mean", "ridge", "pls", "svr", "rf", "gbm")
GRIDS_SMALL = {  # the "fast" preset: one or two candidates per model
    "mean": {},
    "ridge": {"ridge__alpha": [100.0, 1000.0]},
    "pls": {"pls__n_components": [4, 8]},
    "svr": {"svr__C": [3.0]},
    "rf": {"min_samples_leaf": [1, 3]},
    "gbm": {"learning_rate": [0.1]},
}
GRIDS = {
    "mean": {},
    "ridge": {"ridge__alpha": [10.0, 100.0, 1000.0, 10000.0]},
    "pls": {"pls__n_components": [2, 4, 8, 16]},
    "svr": {"svr__C": [1.0, 3.0, 10.0], "svr__epsilon": [0.05, 0.2]},
    "rf": {"min_samples_leaf": [1, 3], "max_features": ["sqrt", 0.3]},
    "gbm": {"learning_rate": [0.05, 0.1], "max_leaf_nodes": [15, 31]},
}


def tune(name: str, X, y, folds, seed: int = 0, n_jobs: int = -1, small: bool = False, **params):
    """Grid search scored by RMSE over `folds` (train/test index pairs). Returns (model refit on all of X, cv RMSE).
    `params` (e.g. n_estimators for rf) are fixed model settings; `small` uses the reduced grids."""
    grids = GRIDS_SMALL if small else GRIDS

    def new():
        return make_model(name, seed, n_jobs, **params)

    if not grids[name]:
        model = new().fit(X, y)
        rmse = float(np.sqrt(np.mean([np.mean((new().fit(X[a], y[a]).predict(X[b]) - y[b]) ** 2) for a, b in folds])))
        return model, rmse
    search = GridSearchCV(new(), grids[name], cv=folds, scoring="neg_root_mean_squared_error", refit=True)
    search.fit(X, y)
    return search.best_estimator_, float(-search.best_score_)
