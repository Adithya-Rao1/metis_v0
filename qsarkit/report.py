"""Markdown report with figures for a finished run folder. Every number comes from metrics.json and the saved
predictions; the caveats are rules applied to those numbers, not free text."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

BLUE, ORANGE, GRAY = "#0072B2", "#D55E00", "#6b7280"


def _fmt(x, nd=2) -> str:
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{nd}f}"


def _save(fig, path: Path, attribution: str | None) -> None:
    """Save a figure; with an attribution (data licensed with a share-alike or attribution term) it is printed
    on the figure itself and stored in the PNG metadata, so it travels with the image."""
    meta = None
    if attribution:
        fig.text(0.01, 0.005, attribution.split(". ")[0][:110], fontsize=5.5, color=GRAY, va="bottom")
        meta = {"Source": attribution[:900]}
    fig.savefig(path, dpi=160, metadata=meta)
    plt.close(fig)


def _figures(run: Path, m: dict, attribution: str | None = None) -> None:
    t = pd.read_csv(run / "test_predictions.csv")
    fig, ax = plt.subplots(figsize=(4.6, 4.4))
    lo, hi = min(t.y.min(), t.pred.min()) - 0.5, max(t.y.max(), t.pred.max()) + 0.5
    ax.plot([lo, hi], [lo, hi], color=GRAY, lw=1)
    for flag, color, label in ((True, BLUE, "inside domain"), (False, ORANGE, "outside domain")):
        s = t[t.in_domain == flag]
        ax.errorbar(
            s.y,
            s.pred,
            yerr=[s.pred - s.lo, s.hi - s.pred],
            fmt="o",
            ms=4,
            color=color,
            alpha=0.7,
            elinewidth=0.6,
            label=label,
        )
    ax.set(xlabel="measured pActivity", ylabel="predicted pActivity", xlim=(lo, hi), ylim=(lo, hi))
    ax.set_title(f"Test set (n={len(t)}), bars: {int(100 * m['conformal']['nominal_coverage'])}% interval")
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout()
    _save(fig, run / "fig_parity.png", attribution)

    fig, ax = plt.subplots(figsize=(4.6, 3.2))
    ax.bar(
        [r["model"] for r in m["models"]],
        [r["cv_rmse"] for r in m["models"]],
        color=BLUE,
        label="grouped CV (training)",
    )
    ax.scatter(
        [r["model"] for r in m["models"]], [r["test_rmse"] for r in m["models"]], color=ORANGE, zorder=3, label="test"
    )
    ax.set(ylabel="RMSE (pActivity units)")
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout()
    _save(fig, run / "fig_models.png", attribution)


def make_report(run_dir: str | Path, attribution: str | None = None) -> Path:
    """Write report.md and the figures into the run folder. `attribution` (e.g. the ChEMBL citation and licence) is
    placed at the top and bottom of the report and on every figure."""
    run = Path(run_dir)
    m = json.loads((run / "metrics.json").read_text())
    _figures(run, m, attribution)
    cfg, cur, s = m["config"], m["curation"], m["sizes"]
    t, ci, yr, cf, dom = m["test"], m["test_ci95"], m["y_randomization"], m["conformal"], m["domain"]
    out = ["# QSAR model report", ""]
    if attribution:
        out += [f"> {attribution}", ""]
    out += [
        f"Best model: **{m['best_model']}** on **{cfg['features']}** features, {cfg['split']} split. "
        f"Test RMSE {_fmt(t['rmse'])} (95% CI {_fmt(ci['rmse'][0])} to {_fmt(ci['rmse'][1])}), "
        f"R² {_fmt(t['r2'])} (95% CI {_fmt(ci['r2'][0])} to {_fmt(ci['r2'][1])}), Spearman {_fmt(t['spearman'])}, n = {t['n']}.",
        "",
    ]
    if cur:
        out += ["## Data curation", "", "| Step | Rows |", "|---|---|"]
        out += [f"| {k.replace('_', ' ')} | {_fmt(v, 2) if isinstance(v, float) else v} |" for k, v in cur.items()]
        if "replicate_sd_pooled" in cur:
            out += [
                "",
                f"Structures with several measurements are merged by the median; none is dropped for disagreeing "
                f"replicates, {cur['structures_flagged_noisy']} are flagged (range above 1 log unit). Across the "
                f"{cur['structures_with_replicates']} structures with replicates the pooled standard deviation is "
                f"{_fmt(cur['replicate_sd_pooled'], 2)} pActivity units. This is an empirical estimate of label variability "
                "from replicate measurements (often from different assays), not a hard limit on achievable accuracy.",
            ]
        out.append("")
    out += [
        "## Split",
        "",
        f"Fit {s['fit']}, calibration {s['calibration']}, test {s['test']} structures "
        f"({cfg['split']} groups; whole groups are never divided between sets). The model is fitted on the fit set only; "
        "the calibration set sets the interval width; the test set is used once.",
        "",
        "## Model comparison",
        "",
        "Selection used the grouped cross-validation RMSE on the fit set only. Test columns are shown for reference.",
        "",
        "| Model | CV RMSE | Test RMSE | Test R² | Test Spearman |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| {r['model']} | {_fmt(r['cv_rmse'])} | {_fmt(r['test_rmse'])} | {_fmt(r['test_r2'])} | {_fmt(r['test_spearman'])} |"
        for r in m["models"]
    ]
    out += ["", "![models](fig_models.png)", "", "## Is the signal real? (y-randomization)", ""]
    out += [
        f"Refitting on shuffled labels {yr['n_runs']} times gave test R² of {_fmt(yr['r2_mean'])} on average "
        f"(best {_fmt(yr['r2_max'])}) and RMSE {_fmt(yr['rmse_mean'])} on average (best {_fmt(yr['rmse_min'])}), "
        f"against R² {_fmt(t['r2'])} and RMSE {_fmt(t['rmse'])} for the real model.",
        "",
        "## Uncertainty",
        "",
        f"Split-conformal intervals at {int(100 * cf['nominal_coverage'])}% nominal coverage have half-width "
        f"{_fmt(cf['half_width'])} pActivity units. Coverage on the test set was {_fmt(100 * cf['test_coverage'], 0)}%. "
        "The guarantee holds when test structures resemble the calibration structures; for new scaffolds it can be lower.",
        "",
        "![parity](fig_parity.png)",
        "",
        "## Applicability domain",
        "",
        f"A structure is inside the domain when its mean Tanimoto similarity to its 3 nearest training structures is at least "
        f"{_fmt(dom['threshold'])} (the 5th percentile of the training set's own leave-one-out similarities). "
        f"{dom['test_inside']} test structures are inside, {dom['test_outside']} outside. "
        f"Mean absolute error inside: {_fmt(dom['mae_inside'])}; outside: {_fmt(dom['mae_outside'])}.",
        "",
        "## Limitations",
        "",
    ]
    notes = [
        "Predictions are statistical estimates from the supplied data, not measurements, and say nothing about selectivity, "
        "safety or pharmacokinetics.",
        "One split and one random seed: the metrics carry sampling noise (see the confidence intervals).",
    ]
    if not m["best_beats_mean_baseline"]:
        notes.insert(
            0,
            "No model beat the mean-value baseline in cross-validation; this dataset does not support a useful model.",
        )
    if s["test"] < 30:
        notes.append(f"The test set has only {s['test']} structures; the confidence intervals are wide.")
    if yr["r2_max"] > 0.2:
        notes.append("Some shuffled-label fits scored well; treat the model's apparent skill with caution.")
    if cf["test_coverage"] < cf["nominal_coverage"] - 0.05:
        notes.append("Interval coverage on the test set is below nominal; intervals are optimistic for this split.")
    if dom["test_outside"] > dom["test_inside"]:
        notes.append(
            "Most test structures are outside the applicability domain: the split asks the model to extrapolate."
        )
    out += [f"- {n}" for n in notes]
    e = m["environment"]
    out += [
        "",
        "## Reproducibility",
        "",
        f"qsarkit {m['version']}, Python {e['python']}, RDKit {e['rdkit']}, scikit-learn {e['sklearn']}, seed {cfg['seed']}. "
        "Configuration is in metrics.json; splits in splits.csv; the fitted model in model.joblib "
        "(load only files you created: joblib files can run code when opened).",
        "",
    ]
    if attribution:
        out += ["## Data attribution", "", attribution, ""]
    path = run / "report.md"
    path.write_text("\n".join(out))
    return path
