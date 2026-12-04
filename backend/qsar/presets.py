"""The two speed presets, as qsarkit Configs.

fast      Morgan counts; models mean, ridge and random forest; one or two hyper-parameter candidates per model; 3
          cross-validation folds; 100 trees; 5 y-randomisation refits; 200 bootstrap resamples. Meant to finish a job
          of a few thousand rows in about a minute on CPU (measured timings: docs/OPERATIONS.md, "QSAR limits").
standard  the toolkit's defaults: 5 models (mean, ridge, random forest, gradient boosting, SVR), full small grids, 5
          folds, 300 trees, 20 y-randomisation refits, 1000 bootstrap resamples.

Both split by whole scaffolds or clusters and use the test set once. A mean-value baseline is always included, so the
result can say whether the model beats it. The wall-clock cap per preset is limits.TIMEOUTS_S."""

from __future__ import annotations

from typing import Any

PRESETS = ("fast", "standard")
SPLITS = ("scaffold", "cluster")


def config(preset: str, split: str, threads: int = 2) -> Any:
    from qsarkit.workflow import Config

    if split not in SPLITS:
        raise ValueError("unknown split")
    if preset == "fast":
        return Config(
            features="morgan",
            split=split,
            models=("mean", "ridge", "rf"),
            cv_folds=3,
            randomization_runs=5,
            rf_trees=100,
            bootstrap_n=200,
            small_grids=True,
            n_jobs=threads,
        )
    if preset == "standard":
        return Config(
            features="morgan",
            split=split,
            models=("mean", "ridge", "rf", "gbm", "svr"),
            cv_folds=5,
            randomization_runs=20,
            rf_trees=300,
            bootstrap_n=1000,
            small_grids=False,
            n_jobs=threads,
        )
    raise ValueError("unknown preset")
