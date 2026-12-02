import hashlib
import json
import math

import pytest

from ml.data import openadmet
from ml.data.loader import load_local
from ml.data.manifest import LicenseError, assert_trainable

HEADER = "Molecule Name,SMILES,LogD,KSOL,HLM CLint,MLM CLint,Caco-2 Permeability Papp A>B,Caco-2 Permeability Efflux,MPPB,MBPB,MGMB\n"
TRAIN = (
    HEADER
    + "a,CCO,1.5,100,10,,,,,,\nb,CCCO,2.5,0,20,,,,,,\nc,not-a-smiles,3.0,5,5,,,,,,\nd,CCCCO,,50,,,,,,,\n"
)
TEST = HEADER + "e,CCCCCO,0.5,10,1,,,,,,\n"
RAW = {u: (TRAIN if "train" in u else TEST).encode() for u in openadmet._EXRX}


def test_logd_is_kept_as_is_and_bad_rows_are_counted(tmp_path):
    p = openadmet.prepare("OADMET_LogD", tmp_path, get=RAW.__getitem__)
    assert load_local("OADMET_LogD", tmp_path) == [("CCO", 1.5), ("CCCO", 2.5), ("CCCCCO", 0.5)]
    meta = json.loads(p.with_suffix(".meta.json").read_text())
    assert meta["selection"]["rows_in"] == 5 and meta["selection"]["label_missing_or_not_numeric"] == 1
    assert meta["cleaning"]["n_unparseable"] == 1 and meta["cleaning"]["n_output"] == 3
    assert [s["sha256"] for s in meta["sources"]] == [
        hashlib.sha256(RAW[u]).hexdigest() for u in openadmet._EXRX
    ]


def test_log10_endpoint_drops_non_positive_values_and_transforms(tmp_path):
    p = openadmet.prepare("OADMET_KSOL", tmp_path, get=RAW.__getitem__)
    rows = load_local("OADMET_KSOL", tmp_path)
    assert rows == [
        ("CCO", pytest.approx(2.0)),
        ("CCCCO", pytest.approx(math.log10(50))),
        ("CCCCCO", pytest.approx(1.0)),
    ] or {s: y for s, y in rows} == {
        "CCO": pytest.approx(2.0),
        "CCCCO": pytest.approx(math.log10(50)),
        "CCCCCO": pytest.approx(1.0),
    }
    meta = json.loads(p.with_suffix(".meta.json").read_text())
    assert meta["selection"]["nonpositive_for_log10"] == 1 and meta["log10"] is True


def test_missing_column_is_an_error(tmp_path):
    bad = {u: b"SMILES,Other\nCCO,1\n" for u in openadmet._EXRX}
    with pytest.raises(ValueError, match="missing column"):
        openadmet.prepare("OADMET_LogD", tmp_path, get=bad.__getitem__)


def test_only_openadmet_ids_and_hosts():
    with pytest.raises(ValueError):
        openadmet.prepare("AMES", get=lambda u: b"")
    assert openadmet._host_ok("https://huggingface.co/datasets/x")
    assert openadmet._host_ok("https://cas-bridge.xethub.hf.co/x")
    for bad in (
        "http://huggingface.co/x",
        "https://evilhuggingface.co/x",
        "https://huggingface.co.evil.com/x",
        "file:///etc/passwd",
    ):
        assert not openadmet._host_ok(bad)
    with pytest.raises(ValueError):
        openadmet.fetch("https://example.com/x.csv")


def test_redirects_to_other_hosts_are_refused():
    h = openadmet._SameFamilyRedirects()
    with pytest.raises(ValueError, match="refusing redirect"):
        h.redirect_request(None, None, 302, "Found", {}, "https://example.com/x")


def test_cyp_files_load_but_stay_untrainable_until_cleared(tmp_path):
    cyp = "Molecule_Name,SMILES,CYP3A4_pIC50_direct_inhibition\nx,CCO,5.5\ny,CCN,\n"
    p = openadmet.prepare("OADMET_CYP3A4", tmp_path, get=lambda u: cyp.encode())
    assert load_local("OADMET_CYP3A4", tmp_path) == [("CCO", 5.5)]
    with pytest.raises(LicenseError):
        assert_trainable("OADMET_CYP3A4")
    assert p.exists()


def test_every_spec_has_a_manifest_entry_and_a_config():
    from pathlib import Path

    import yaml

    from ml.data.manifest import load_manifest

    m = load_manifest()
    used = {
        d for f in Path("ml/train/configs").glob("*.yaml") for d in yaml.safe_load(f.read_text())["datasets"]
    }
    for ds in openadmet.SPECS:
        assert ds in m and ds in used
