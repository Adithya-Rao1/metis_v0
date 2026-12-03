import numpy as np
import pytest

from ml.data.baselines import GSE_NOTE, crippen_logp, gse_logs, rf_baseline, rf_predict
from ml.data.cards import render_card, write_card
from ml.data.loader import cache_path, load_local, main
from ml.data.manifest import LicenseError

S = ["CCO", "CCCO", "CCCCO", "c1ccccc1", "Cc1ccccc1", "CCc1ccccc1", "CCN", "CCCN", "CCCCN", "c1ccncc1"]


def test_rf_regression_and_classification():
    y = np.array([crippen_logp(s) for s in S])
    m = rf_baseline(S, y, "regression", n_estimators=20)
    assert rf_predict(m, S, "regression").shape == (10,)
    c = rf_baseline(S, [int("c1" in s) for s in S], "classification", n_estimators=20)
    p = rf_predict(c, S, "classification")
    assert ((p >= 0) & (p <= 1)).all()


def test_gse_and_crippen():
    v, used = gse_logs("CCCCCC")
    assert not used and abs(v - (0.5 - crippen_logp("CCCCCC"))) < 1e-9
    v2, used2 = gse_logs("CCCCCC", 125.0)
    assert used2 and abs(v2 - (v - 1.0)) < 1e-9
    assert "missing" in GSE_NOTE


def test_card_content():
    t = render_card("AMES", 100, "scaffold", (80, 10, 10))
    for w in ["Size", "Units", "scaffold", "pending", "NOT cleared", "Limitations", "TDC", "Xu et al."]:
        assert w in t
    # FreeSolv was cleared (CC-BY-4.0, owner-verified 2026-11-05): its card must say so and credit the source.
    fs = render_card("FreeSolv", None, None)
    assert "License status: cleared" in fs and "EXCLUDED" not in fs and "CC-BY-4.0" in fs
    # A pending dataset (OpenADMET CYP) is not cleared.
    cyp = render_card("OADMET_CYP3A4", None, None)
    assert "NOT cleared" in cyp and "EXCLUDED" not in cyp
    with pytest.raises(ValueError):
        render_card("AMES", 10, "random")


def test_write_card(tmp_path):
    assert write_card("hERG", out_dir=tmp_path).read_text().startswith("# Data card")


@pytest.fixture
def excluded_manifest(tmp_path, monkeypatch):
    """The shipped manifest currently has no excluded dataset, so cover the excluded gate with a temp manifest
    (the shipped manifest is not touched)."""
    from ml.data import loader, manifest

    p = tmp_path / "excluded_manifest.yaml"
    p.write_text(
        "datasets:\n  - {id: NC_Excluded, name: NC, source_url: u, endpoint: e, kind: regression, units: u, "
        "license_as_stated: CC BY-NC-SA, license_status: excluded, date_checked: null, confirmed_by: null, notes: n}\n"
    )
    real = manifest.assert_loadable
    monkeypatch.setattr(
        loader, "assert_loadable", lambda d: real(d, p if d == "NC_Excluded" else manifest.MANIFEST_PATH)
    )
    return p


def test_loader_cache_and_gates(tmp_path, excluded_manifest):
    (tmp_path / "AMES.csv").write_text("Drug_ID,Drug,Y\na,CCO,1\nb,CCN,0\n")
    assert load_local("AMES", tmp_path) == [("CCO", 1.0), ("CCN", 0.0)]
    with pytest.raises(FileNotFoundError):
        load_local("hERG", tmp_path)
    with pytest.raises(LicenseError):
        load_local("NC_Excluded", tmp_path)
    # FreeSolv is cleared now: the licence gate passes and only the missing cache file stops it
    with pytest.raises(FileNotFoundError):
        load_local("FreeSolv", tmp_path)
    # pending datasets are loadable (inspection only), also stopped only by the missing cache file
    with pytest.raises(FileNotFoundError):
        load_local("OADMET_CYP3A4", tmp_path)


def test_cli_does_not_download_without_flag(capsys, excluded_manifest):
    assert main(["AMES"]) == 1
    assert main(["--list"]) == 0
    with pytest.raises(LicenseError):
        main(["NC_Excluded", "--download"])


@pytest.mark.parametrize("m", ["Random", "RANDOM", "random ", "random", "stratified_random", "kfold"])
def test_f28_card_rejects_non_allowed_splits(m):
    with pytest.raises(ValueError):
        render_card("hERG", 10, m)


@pytest.mark.parametrize("bad", ["../../evil", "a/b", "x.csv", "", "a b"])
def test_f27_cache_path_rejects_bad_ids(tmp_path, bad):
    with pytest.raises(ValueError):
        cache_path(bad, tmp_path)


def test_f27_cache_path_ok(tmp_path):
    assert cache_path("hERG", tmp_path) == tmp_path / "hERG.csv"


@pytest.mark.parametrize("cell", ["nan", "inf", "-inf"])
def test_f29b_load_local_rejects_non_finite(tmp_path, cell):
    (tmp_path / "hERG.csv").write_text(f"Drug,Y\nCCO,1\nCCN,{cell}\n")
    with pytest.raises(ValueError, match="row 2"):
        load_local("hERG", tmp_path)


def test_f36_single_class_classifier_predicts():
    m = rf_baseline(["CCO", "CCN", "CCC"], np.array([0, 0, 0]), "classification", n_estimators=5)
    assert rf_predict(m, ["CCO"], "classification").tolist() == [0.0]
    m = rf_baseline(["CCO", "CCN", "CCC"], np.array([1, 1, 1]), "classification", n_estimators=5)
    assert rf_predict(m, ["CCO"], "classification").tolist() == [1.0]
