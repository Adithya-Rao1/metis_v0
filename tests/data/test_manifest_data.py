import pytest

from ml.data.manifest import LicenseError, assert_loadable, assert_trainable, load_manifest

EXPECTED = {
    "hERG",
    "hERG_Karim",
    "AMES",
    "LD50_Zhu",
    "DILI",
    "Solubility_AqSolDB",
    "Caco2_Wang",
    "PAMPA_NCATS",
    "Half_Life_Obach",
    "Clearance_Microsome_AZ",
    "Clearance_Hepatocyte_AZ",
    "Lipophilicity_AstraZeneca",
    "FreeSolv",
    "Biogen_KineticSolubility",
}
OADMET_CLEARED = {
    "OADMET_LogD",
    "OADMET_KSOL",
    "OADMET_HLM",
    "OADMET_MLM",
    "OADMET_Caco2_Papp",
    "OADMET_Caco2_Efflux",
    "OADMET_MPPB",
}
OADMET_PENDING = {"OADMET_CYP1A2", "OADMET_CYP2C9", "OADMET_CYP2D6", "OADMET_CYP3A4"}
EXPECTED = EXPECTED | OADMET_CLEARED | OADMET_PENDING


def test_entries_and_fields():
    m = load_manifest()
    assert set(m) == EXPECTED
    for e in m.values():
        assert e.license_status in {"cleared", "pending", "excluded"}
        if e.license_status == "cleared":
            assert e.date_checked and e.confirmed_by
        else:
            assert e.date_checked is None and e.confirmed_by is None
    assert "logD" in m["Lipophilicity_AstraZeneca"].endpoint


def test_only_the_confirmed_datasets_are_trainable():
    """Clearing a dataset is a deliberate act: it must be added here too."""
    m = load_manifest()
    assert {i for i, e in m.items() if e.license_status == "cleared"} == {"FreeSolv"} | OADMET_CLEARED
    for id_, e in m.items():
        if e.license_status == "cleared":
            assert assert_trainable(id_).id == id_
        else:
            with pytest.raises(LicenseError):
                assert_trainable(id_)
    for id_ in OADMET_PENDING:
        assert m[id_].license_status == "pending"


def test_freesolv_cleared_and_loadable_while_pending_loadable_but_not_trainable(tmp_path):
    # FreeSolv: CC-BY-4.0, owner-verified 2026-11-05 (commit 9c9de74)
    assert assert_loadable("FreeSolv").id == "FreeSolv"
    assert assert_trainable("FreeSolv").license_status == "cleared"
    assert assert_loadable("AMES").id == "AMES"
    # pending (OpenADMET CYP): loadable for inspection, never trainable
    assert assert_loadable("OADMET_CYP3A4").id == "OADMET_CYP3A4"
    with pytest.raises(LicenseError):
        assert_trainable("OADMET_CYP3A4")


def test_excluded_dataset_never_loadable_or_trainable(tmp_path):
    p = tmp_path / "m.yaml"
    p.write_text(
        "datasets:\n  - {id: NC_Excluded, name: N, source_url: u, endpoint: e, kind: regression, units: u, license_as_stated: CC BY-NC-SA, license_status: excluded, date_checked: null, confirmed_by: null, notes: n}\n"
    )
    with pytest.raises(LicenseError):
        assert_loadable("NC_Excluded", p)
    with pytest.raises(LicenseError):
        assert_trainable("NC_Excluded", p)


def test_cleared_requires_confirmation_and_trainable(tmp_path):
    base = tmp_path / "m.yaml"
    base.write_text(
        "datasets:\n  - {id: X, name: X, source_url: u, endpoint: e, kind: regression, units: u, license_as_stated: CC BY 4.0, license_status: cleared, date_checked: null, confirmed_by: null, notes: n}\n"
    )
    with pytest.raises(ValueError):
        load_manifest(base)
    base.write_text(
        base.read_text().replace(
            "date_checked: null, confirmed_by: null", "date_checked: 2026-01-01, confirmed_by: owner"
        )
    )
    assert assert_trainable("X", base).id == "X"


def test_cleared_with_unallowed_licence_refused_even_for_freesolv_id(tmp_path):
    p = tmp_path / "m.yaml"
    p.write_text(
        "datasets:\n  - {id: FreeSolv, name: F, source_url: u, endpoint: e, kind: regression, units: u, license_as_stated: s, license_status: cleared, date_checked: 2026-01-01, confirmed_by: x, notes: n}\n"
    )
    with pytest.raises(LicenseError):
        assert_trainable("FreeSolv", p)
    with pytest.raises(LicenseError):
        assert_loadable("FreeSolv", p)


def _entry(**kw):
    d = dict(
        id="X",
        name="X",
        source_url="https://example.org/x",
        endpoint="e",
        kind="regression",
        units="u",
        license_as_stated="CC BY 4.0",
        license_status="cleared",
        date_checked="2026-01-01",
        confirmed_by="owner",
        notes="n",
    )
    d.update(kw)
    return "datasets:\n  - " + "{" + ", ".join(f"{k}: {v!r}" for k, v in d.items()) + "}\n"


def _load(tmp_path, **kw):
    p = tmp_path / "m.yaml"
    p.write_text(_entry(**kw))
    return load_manifest(p)


def test_valid_cleared_entry_loads(tmp_path):
    assert "X" in _load(tmp_path)


@pytest.mark.parametrize(
    "kw",
    [
        {"license_as_stated": "CC BY-NC-SA 4.0"},
        {"license_as_stated": "CC BY-ND 4.0"},
        {"license_as_stated": "Non-commercial research only"},
        {"license_as_stated": "unchecked"},
    ],
)
def test_f25_f26_cleared_rejects_nc_nd_and_unverified_licences(tmp_path, kw):
    with pytest.raises(ValueError):
        _load(tmp_path, **kw)


@pytest.mark.parametrize(
    "kw",
    [
        {"date_checked": "not a date"},
        {"date_checked": "2999-01-01"},
        {"date_checked": ""},
        {"confirmed_by": "False"},
        {"confirmed_by": ""},
        {"confirmed_by": "x"},
    ],
)
def test_f26_cleared_requires_valid_provenance(tmp_path, kw):
    with pytest.raises(ValueError):
        _load(tmp_path, **kw)


@pytest.mark.parametrize("bad", ["../../evil", "a b", "a/b", "x.csv", "", "a-b"])
def test_f27_bad_ids_rejected(tmp_path, bad):
    with pytest.raises(ValueError):
        _load(tmp_path, id=bad, license_status="pending", date_checked=None, confirmed_by=None)
