"""Read a bioactivity table, standardize structures, convert to pActivity and merge replicate measurements.

`curate` returns the cleaned table and a report with the number of rows removed at every step."""

from __future__ import annotations

import numpy as np
import pandas as pd
from rdkit import Chem, RDLogger
from rdkit.Chem.MolStandardize import rdMolStandardize

RDLogger.DisableLog("rdApp.*")

TO_MOLAR = {"M": 1.0, "mM": 1e-3, "uM": 1e-6, "µM": 1e-6, "nM": 1e-9, "pM": 1e-12}
MIN_HEAVY, MAX_HEAVY = 5, 100
_chooser = rdMolStandardize.LargestFragmentChooser()
_uncharger = rdMolStandardize.Uncharger()


def standardize_smiles(smiles: str) -> str | None:
    """Largest fragment, neutralized, canonical isomeric SMILES; None if unreadable or outside the size range."""
    mol = Chem.MolFromSmiles(smiles) if isinstance(smiles, str) else None
    if mol is None:
        return None
    try:
        mol = _uncharger.uncharge(_chooser.choose(mol))
        Chem.SanitizeMol(mol)
    except Exception:  # noqa: BLE001 - any RDKit failure means the structure is unusable
        return None
    if not MIN_HEAVY <= mol.GetNumHeavyAtoms() <= MAX_HEAVY:
        return None
    if not any(a.GetSymbol() == "C" for a in mol.GetAtoms()):
        return None
    return Chem.MolToSmiles(mol)


def to_pactivity(values, units) -> np.ndarray:
    """-log10(molar concentration). `units` is one unit for all values or one per value; unknown units give NaN."""
    # non-numeric cells ("n/a", ">10", empty) become NaN and are counted as missing by curate, instead of raising
    v = pd.to_numeric(pd.Series(np.asarray(values, dtype=object).ravel()), errors="coerce").to_numpy(float)
    v = v.reshape(np.shape(values))
    u = np.broadcast_to(np.asarray(units, dtype=object), v.shape)
    scale = np.array([TO_MOLAR.get(str(x), np.nan) for x in u])
    with np.errstate(divide="ignore", invalid="ignore"):
        return -np.log10(v * scale)


def curate(
    df: pd.DataFrame,
    smiles_col: str = "smiles",
    value_col: str = "value",
    unit_col: str | None = None,
    unit: str | None = "nM",
    relation_col: str | None = None,
    flag_spread: float = 1.0,
    id_col: str | None = None,
    pactivity_col: str | None = None,
    assay_col: str | None = None,
    confidence_col: str | None = None,
    min_confidence: int | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Clean `df` into one row per structure with columns smiles, y (pActivity), n_measurements, spread, noisy, ids.

    Steps: drop unreadable structures; keep exact ("=") measurements when a relation column is given; drop
    missing values; take the median of replicates. `pactivity_col` (e.g. ChEMBL's pchembl_value) is used as pActivity
    directly instead of converting `value_col` from `unit`. No structure is dropped for disagreeing replicates: those
    whose replicates span more than `flag_spread` log units are marked `noisy`, and the report gives the pooled
    replicate standard deviation as an empirical measure of label variability (it is not a bound on model accuracy).
    With `assay_col` that SD is split into replicates within one assay and differences between assays. With
    `confidence_col` and `min_confidence`, rows from assays below that ChEMBL confidence score (or without one) are
    dropped first; the score describes how certain the target assignment is, not how comparable the assays are."""
    rep: dict = {"rows_in": len(df)}
    work = pd.DataFrame({"raw": df[smiles_col].to_numpy()})
    work["smiles"] = work["raw"].map(standardize_smiles)
    work["id"] = df[id_col].astype(str).to_numpy() if id_col else ""
    if pactivity_col:
        work["y"] = pd.to_numeric(df[pactivity_col], errors="coerce").to_numpy()
    else:
        units = df[unit_col].to_numpy() if unit_col else unit
        work["y"] = to_pactivity(df[value_col].to_numpy(), units)
    work["assay"] = df[assay_col].astype(str).to_numpy() if assay_col else ""
    work["conf"] = pd.to_numeric(df[confidence_col], errors="coerce").to_numpy() if confidence_col else np.nan
    work["rel"] = df[relation_col].astype(str).to_numpy() if relation_col else "="

    ok = work["smiles"].notna()
    rep["unreadable_or_out_of_size_range"] = int((~ok).sum())
    work = work[ok]
    if confidence_col and min_confidence is not None:
        ok = work["conf"] >= min_confidence
        rep["below_confidence_threshold"] = int((~ok).sum())
        work = work[ok]
    ok = work["rel"].isin(["=", "nan", ""])
    rep["censored_removed"] = int((~ok).sum())
    work = work[ok]
    ok = np.isfinite(work["y"])
    rep["missing_or_nonpositive_value"] = int((~ok).sum())
    work = work[ok]

    g = work.groupby("smiles")
    out = pd.DataFrame(
        {
            "y": g["y"].median(),
            "n_measurements": g["y"].size(),
            "spread": g["y"].agg(lambda s: float(s.max() - s.min())),
            "sd": g["y"].std(ddof=1),
            "ids": g["id"].agg(lambda s: ";".join(sorted(set(s)))),
        }
    ).reset_index()
    rep["rows_after_cleaning"] = len(work)
    rep["unique_structures"] = len(out)
    out["noisy"] = out["spread"] > flag_spread
    multi = out["n_measurements"] > 1
    rep["structures_with_replicates"] = int(multi.sum())
    rep["structures_flagged_noisy"] = int(out["noisy"].sum())
    rep["replicate_sd_pooled"] = float(np.sqrt((out.loc[multi, "sd"] ** 2).mean())) if multi.any() else float("nan")
    out = out.drop(columns="sd")
    if assay_col:
        rep.update(_replicate_variability(work))
    rep["rows_out"] = len(out)
    rep["y_min"], rep["y_max"] = float(out["y"].min()), float(out["y"].max())
    return out, rep


def _pooled_sd(variances: pd.Series) -> float:
    return float(np.sqrt(variances.mean())) if len(variances) else float("nan")


def _replicate_variability(work: pd.DataFrame) -> dict:
    """Pooled SD of repeats inside one assay vs. of the same structure measured in different assays."""
    per_assay = work.groupby(["smiles", "assay"])["y"]
    same = per_assay.var(ddof=1).dropna()
    med = per_assay.median().groupby("smiles")
    cross = med.var(ddof=1).dropna()
    return {
        "same_assay_replicate_groups": int(len(same)),
        "same_assay_sd_pooled": _pooled_sd(same),
        "structures_in_several_assays": int(len(cross)),
        "cross_assay_sd_pooled": _pooled_sd(cross),
    }
