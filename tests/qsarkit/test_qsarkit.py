import numpy as np
import pandas as pd
import pytest

from qsarkit import chembl
from qsarkit.conformal import SplitConformal
from qsarkit.data import curate, standardize_smiles, to_pactivity
from qsarkit.domain import ApplicabilityDomain
from qsarkit.evaluate import metrics
from qsarkit.features import Featurizer
from qsarkit.models import make_model
from qsarkit.splits import cluster_split, scaffold_groups, scaffold_split
from qsarkit.workflow import Config, UntrustedModelError, load, predict, run


def test_standardize_strips_salt_and_charge():
    assert standardize_smiles("c1ccccc1C(=O)[O-].[Na+]") == "O=C(O)c1ccccc1"
    assert standardize_smiles("not smiles") is None
    assert standardize_smiles("C") is None


def test_pactivity_units():
    assert to_pactivity([10], "nM")[0] == pytest.approx(8.0)
    assert to_pactivity([1], "uM")[0] == pytest.approx(6.0)
    assert np.isnan(to_pactivity([1], "furlongs")[0])


def test_curate_merges_replicates_and_flags_inconsistent():
    df = pd.DataFrame(
        {
            "smiles": ["c1ccccc1O", "Oc1ccccc1", "c1ccccc1N", "c1ccccc1N", "c1ccccc1Cl", "c1ccccc1F", "bad"],
            "value": [10, 14, 10, 1000, 5, 5, 1],
            "rel": ["=", "=", "=", "=", ">", "=", "="],
        }
    )
    out, rep = curate(df, relation_col="rel")
    assert set(out.smiles) == {"Oc1ccccc1", "Fc1ccccc1", "Nc1ccccc1"}
    assert rep["censored_removed"] == 1
    assert rep["structures_flagged_noisy"] == 1
    assert (
        out.set_index("smiles").loc["Nc1ccccc1", "noisy"]
        and not out.set_index("smiles").loc["Oc1ccccc1", "noisy"]
    )
    assert rep["structures_with_replicates"] == 2 and rep["replicate_sd_pooled"] > 0
    assert rep["unreadable_or_out_of_size_range"] == 1
    assert out.set_index("smiles").loc["Oc1ccccc1", "n_measurements"] == 2


def test_featurizer_is_fit_on_training_only_and_deterministic():
    smi = ["CCOc1ccccc1", "CCCOc1ccccc1", "c1ccc2ccccc2c1", "CCN(CC)CC"]
    f = Featurizer("morgan+rdkit2d").fit(smi)
    a, b = f.transform(smi), f.transform(smi)
    assert a.shape[1] == len(f.names) and np.array_equal(a, b) and np.isfinite(a).all()


def test_splits_keep_groups_whole(synthetic):
    smi = synthetic.smiles.tolist()
    for fn in (scaffold_split, cluster_split):
        tr, te = fn(smi, 0.2)
        assert not set(tr) & set(te) and len(tr) + len(te) == len(smi) and len(te) > 0
    g = scaffold_groups(smi)
    tr, te = scaffold_split(smi, 0.2)
    assert not set(g[tr]) & set(g[te])


def test_conformal_covers_on_exchangeable_data():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(2000, 3))
    y = x[:, 0] + rng.normal(0, 0.5, 2000)
    m = make_model("ridge", alpha=1.0).fit(x[:500], y[:500])
    c = SplitConformal(m, 0.1).calibrate(x[500:1000], y[500:1000])
    _, lo, hi = c.predict_interval(x[1000:])
    assert 0.86 <= c.coverage(y[1000:], lo, hi) <= 0.94


def test_domain_flags_far_structures():
    ad = ApplicabilityDomain().fit(
        ["CCOc1ccccc1", "CCCOc1ccccc1", "CCCCOc1ccccc1", "CCOc1ccccc1C", "CCOc1ccccc1Cl", "CCOc1ccccc1F"]
    )
    assert ad.inside(["CCCCCOc1ccccc1"])[0]
    assert not ad.inside(["C1CC2CCC1CC2N(C)C(=O)OCC"])[0]


def test_metrics_perfect_and_constant():
    assert metrics([1, 2, 3], [1, 2, 3])["r2"] == 1.0
    assert np.isnan(metrics([1, 2, 3], [2, 2, 2])["pearson"])


def test_workflow_learns_signal_and_reports(synthetic, tmp_path):
    res = run(
        synthetic[["smiles", "y"]], Config(models=("mean", "ridge", "rf"), randomization_runs=5), tmp_path
    )
    assert res["best_model"] != "mean"
    assert res["test"]["r2"] > 0.5
    assert res["y_randomization"]["r2_max"] < res["test"]["r2"]
    assert res["conformal"]["test_coverage"] >= 0.7
    for name in ("model.joblib", "metrics.json", "splits.csv", "test_predictions.csv"):
        assert (tmp_path / name).exists()
    out = predict(tmp_path, ["c1ccc(Cl)cc1F", "garbage"])
    assert (
        0 < out.loc[0, "nearest_similarity"] <= 1
        and out.loc[0, "nearest_similarity"] >= out.loc[0, "similarity"] - 1e-9
    )
    assert out.loc[0, "lo"] < out.loc[0, "pred"] < out.loc[0, "hi"]
    assert pd.isna(out.loc[1, "pred"])
    from qsarkit.report import make_report

    assert "Limitations" in make_report(tmp_path).read_text()


def test_workflow_on_pure_noise_does_not_claim_skill(synthetic, tmp_path):
    noisy = synthetic[["smiles"]].copy()
    noisy["y"] = np.random.default_rng(3).normal(6, 1, len(noisy))
    res = run(noisy, Config(models=("mean", "ridge", "rf"), randomization_runs=5), tmp_path)
    assert res["test"]["r2"] < 0.2


def test_chembl_pagination_uses_injected_getter():
    pages = {
        "/chembl/api/data/activity.json?target_chembl_id=CHEMBL1&standard_type=IC50&limit=200&assay_type=B": {
            "activities": [{"canonical_smiles": "CCO", "standard_value": "5", "assay_chembl_id": "A1"}],
            "page_meta": {"next": "/next"},
        },
        "/next": {
            "activities": [{"canonical_smiles": "CCC", "standard_value": "7", "assay_chembl_id": "A2"}],
            "page_meta": {"next": None},
        },
        "/chembl/api/data/assay.json?target_chembl_id=CHEMBL1&limit=1000": {
            "assays": [
                {"assay_chembl_id": "A1", "confidence_score": 9},
                {"assay_chembl_id": "A2", "confidence_score": 4},
            ],
            "page_meta": {"next": None},
        },
    }
    df = chembl.fetch_activities("CHEMBL1", get=lambda url: pages[url.removeprefix(chembl.BASE)])
    assert df.canonical_smiles.tolist() == ["CCO", "CCC"]
    assert df.confidence_score.tolist() == [9, 4]


def test_curate_uses_pactivity_column():
    df = pd.DataFrame({"smiles": ["c1ccccc1O", "c1ccccc1N"], "value": [1, 1], "p": [7.5, np.nan]})
    out, rep = curate(df, pactivity_col="p")
    assert list(out.smiles) == ["Oc1ccccc1"] and out.y.iloc[0] == pytest.approx(7.5)
    assert rep["missing_or_nonpositive_value"] == 1


def test_curate_confidence_filter_and_assay_split():
    df = pd.DataFrame(
        {
            "smiles": ["c1ccccc1O"] * 5 + ["c1ccccc1N"] * 2,
            "p": [6.0, 6.2, 7.0, 7.2, 5.0, 8.0, 8.0],
            "assay": ["a1", "a1", "a2", "a2", "a3", "a1", "a1"],
            "conf": [9, 9, 8, 8, 4, 9, 9],
        }
    )
    out, rep = curate(df, pactivity_col="p", assay_col="assay", confidence_col="conf", min_confidence=8)
    assert rep["below_confidence_threshold"] == 1  # the assay with score 4
    assert out.set_index("smiles").loc["Oc1ccccc1", "n_measurements"] == 4
    assert rep["structures_in_several_assays"] == 1  # phenol in a1 and a2; aniline only in a1
    assert rep["same_assay_replicate_groups"] == 3
    assert rep["same_assay_sd_pooled"] == pytest.approx(np.sqrt((0.02 + 0.02 + 0.0) / 3))
    assert rep["cross_assay_sd_pooled"] == pytest.approx(abs(6.1 - 7.1) / np.sqrt(2))


# ---------------------------------------------------------------------------------------------------------------
# Tests added when qsarkit was vendored into Metis (each one failed or was impossible before the change).


def test_to_pactivity_survives_non_numeric_cells():
    out = to_pactivity(["10", "n/a", ">5", "", 100], "nM")  # raised ValueError before
    assert out[0] == pytest.approx(8.0) and out[4] == pytest.approx(7.0)
    assert np.isnan(out[1:4]).all()


def test_curate_counts_non_numeric_values_as_missing():
    df = pd.DataFrame({"smiles": ["c1ccccc1O", "c1ccccc1N", "c1ccccc1Cl"], "value": ["10", "n/a", ">5"]})
    out, rep = curate(df)
    assert list(out.smiles) == ["Oc1ccccc1"] and rep["missing_or_nonpositive_value"] == 2


class _Zero:
    def predict(self, X):
        return np.zeros(len(X))


def test_conformal_uses_the_exact_rank():
    res = (
        np.arange(1, 51) / 50
    )  # 50 residuals 0.02 .. 1.0; alpha 0.1: k = ceil(51 * 0.9) = 46 -> 46th smallest = 0.92
    c = SplitConformal(_Zero(), 0.1).calibrate(np.zeros((50, 1)), res)
    assert c.half_width == pytest.approx(0.92)


def test_conformal_with_too_few_points_falls_back_to_the_largest_residual():
    c = SplitConformal(_Zero(), 0.1).calibrate(np.zeros((5, 1)), [1, 2, 3, 4, 5])
    assert c.half_width == 5.0


def test_predict_with_only_unreadable_input_still_has_every_column(synthetic, tmp_path):
    run(
        synthetic[["smiles", "y"]],
        Config(models=("mean", "ridge"), randomization_runs=2, bootstrap_n=50),
        tmp_path,
    )
    out = predict(tmp_path, ["garbage", "also garbage"])
    assert {"pred", "lo", "hi", "similarity", "in_domain", "nearest_training", "nearest_similarity"} <= set(
        out.columns
    )
    assert out.pred.isna().all()


def test_speed_knobs_are_honoured(synthetic, tmp_path):
    cfg = Config(
        models=("mean", "rf"), rf_trees=7, bootstrap_n=20, small_grids=True, randomization_runs=2, n_jobs=1
    )
    res = run(synthetic[["smiles", "y"]], cfg, tmp_path)
    assert res["y_randomization"]["n_runs"] == 2
    assert load(tmp_path)["model"].n_estimators == 7


def test_load_refuses_symlinks_wrong_digest_and_writable_files(synthetic, tmp_path):
    import hashlib

    run_dir = tmp_path / "run"
    run(
        synthetic[["smiles", "y"]],
        Config(models=("mean", "ridge"), randomization_runs=2, bootstrap_n=20),
        run_dir,
    )
    f = run_dir / "model.joblib"
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    assert "model" in load(run_dir, digest)
    with pytest.raises(UntrustedModelError):
        load(run_dir, "0" * 64)
    f.chmod(0o666)
    with pytest.raises(UntrustedModelError):
        load(run_dir, digest)
    f.chmod(0o600)
    link = tmp_path / "linked"
    link.mkdir()
    (link / "model.joblib").symlink_to(f)
    with pytest.raises(UntrustedModelError):
        load(link, digest)


def test_chembl_inputs_are_validated_before_any_request():
    def boom(url):
        raise AssertionError("no request may be made")

    for target, stype in (
        ("CHEMBL203/../x", "IC50"),
        ("chembl203", "IC50"),
        ("CHEMBL203", "IC50&limit=1"),
        ("T", "IC50"),
    ):
        with pytest.raises(ValueError):
            chembl.fetch_activities(target, stype, get=boom)


def test_chembl_http_get_refuses_other_hosts_and_schemes():
    for url in (
        "http://www.ebi.ac.uk/chembl/api/data/x",
        "https://evil.example/chembl/api/data/x",
        "https://www.ebi.ac.uk.evil.example/chembl/api/data/x",
        "https://www.ebi.ac.uk/other",
    ):
        with pytest.raises(ValueError):
            chembl._http_get(url)


def test_chembl_record_cap_is_exact():
    page = {
        "activities": [{"canonical_smiles": "CCO", "assay_chembl_id": f"A{i}"} for i in range(200)],
        "page_meta": {"next": "/chembl/api/data/activity.json?p=2"},
    }
    assays = {"assays": [], "page_meta": {"next": None}}

    def get(url):
        return assays if "assay.json" in url else page

    assert len(chembl.fetch_activities("CHEMBL1", max_records=250, get=get)) == 250
