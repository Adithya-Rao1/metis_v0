"""Advanced mode over the API: flag off means 404, specs are validated, the protocol of a prepared job can be replaced."""

import json
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import router, runner, store, tools
from backend.mdprep.auth import current_user
from backend.schemas.interfaces import UserCtx

USER = UserCtx(id=uuid4(), tier="free", email_verified=True)
OTHER = UserCtx(id=uuid4(), tier="free", email_verified=True)
TOP = "[ moleculetype ]\nPROT 3\n[ atoms ]\n1 CT 1 ALA N 1 -0.5 14.0\n[ molecules ]\nPROT 1\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])


def _client(user=USER):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


def _prepared(user=USER, params=None):
    jid, d = store.new_job(str(user.id), "prepare", params or {"prod_ns": 1.0, "temperature": 300.0})
    (d / "run").mkdir()
    (d / "run" / "system.top").write_text(TOP)
    (d / "run" / "system.gro").write_text("x")
    store.update_meta(d, state="done")
    return jid, d


def test_flag_off_everything_advanced_is_404(monkeypatch):
    monkeypatch.delenv("METIS_ENABLE_MD_ADVANCED", raising=False)
    c = _client()
    jid, _ = _prepared()
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "advanced": {}}).status_code == 404
    assert c.post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {}}).status_code == 404
    assert c.get(f"/mdprep/jobs/{jid}/recipe").status_code == 404
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 202  # the standard request is unaffected


def test_config_reports_the_flag(monkeypatch):
    from backend.main import create_app

    monkeypatch.setenv("METIS_ENABLE_MD_ADVANCED", "1")
    assert TestClient(create_app()).get("/config").json()["md_advanced"] is True
    monkeypatch.delenv("METIS_ENABLE_MD_ADVANCED")
    assert TestClient(create_app()).get("/config").json()["md_advanced"] is False


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("METIS_ENABLE_MD_ADVANCED", "1")


def test_advanced_spec_is_stored_with_the_job(on):
    c = _client()
    spec = {"water": {"mode": "all"}, "protocol": {"seed": 5, "thermostat": {"type": "nose-hoover", "tau_t_ps": 1.0}}}
    r = c.post("/mdprep/jobs", json={"pdb_id": "1M17", "advanced": spec})
    assert r.status_code == 202, r.text
    meta = store.read_meta(store.job_dir(str(USER.id), r.json()["id"]))
    assert meta["params"]["advanced"]["protocol"]["seed"] == 5


@pytest.mark.parametrize(
    "spec",
    [
        {"protocol": {"mdp_overrides": {"include": "/etc/passwd"}}},
        {"protocol": {"mdp_overrides": {"define": "-DX"}}},
        {"protocol": {"equil": [{"ns": 30}, {"ns": 30}]}},
        {"protocol": {"prod": {"ns": 5000}}},
        {"protocol": {"temperature": 900}},
        {"protocol": {"em": {"steps": 10**9}}},
        {"protonation": [{"chain": "A", "resnum": 1, "state": "HIX"}]},
        {"protonation": [{"chain": "A", "resnum": 1, "state": "HID"}, {"chain": "A", "resnum": 1, "state": "HIE"}]},
        {"mutations": [{"chain": "A", "resnum": i, "to": "ALA"} for i in range(1, 7)]},
        {"mutations": [{"chain": "A", "resnum": 1, "to": "XXX"}]},
        {"ions": ["FE"]},
        {"water": {"mode": "near_ligand", "radius_A": 99}},
        {"disulfides": {"mode": "explicit"}},
        {"termini": [{"chain": "A/../", "n": "cap"}]},
        {"unknown": 1},
        {"protocol": {"output": {"xtc_every_ps": 0.01}}},
    ],
)
def test_bad_specs_are_rejected_before_any_job_is_made(on, spec):
    c = _client()
    r = c.post("/mdprep/jobs", json={"pdb_id": "1M17", "advanced": spec})
    assert r.status_code == 422, r.text
    assert store.count_jobs(str(USER.id)) == 0


def test_trajectory_size_limit_is_enforced(on):
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1M17", "prod_ns": 2000, "advanced": {"protocol": {"output": {"xtc_every_ps": 1.0}}}})
    assert r.status_code == 422 and "frames" in r.text


def test_membrane_with_advanced_is_refused(on):
    assert _client().post("/mdprep/jobs", json={"pdb_id": "1M17", "membrane": True, "advanced": {}}).status_code == 422


def test_edit_protocol_of_a_prepared_job(on):
    c = _client()
    jid, d = _prepared()
    r = c.post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {"equil": [{"ns": 0.02, "ensemble": "NVT"}], "seed": 9}})
    assert r.status_code == 200, r.text
    assert r.json()["stages"] == ["em", "eq1", "prod"]
    run = d / "run"
    assert (run / "eq1.mdp").exists() and not (run / "npt4.mdp").exists()
    assert "gen_seed = 9" in (run / "eq1.mdp").read_text()
    assert "Protocol edited after preparation" in (run / "CHANGELOG.md").read_text()
    rec = c.get(f"/mdprep/jobs/{jid}/recipe").json()
    assert rec["advanced"]["protocol"]["seed"] == 9 and rec["request"]["prod_ns"] == 1.0


def test_edit_protocol_refused_when_a_simulation_was_started(on):
    c = _client()
    jid, d = _prepared()
    (d / "run_state.json").write_text("{}")
    assert c.post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {}}).status_code == 409


def test_edit_protocol_bad_value_leaves_files_untouched(on):
    c = _client()
    jid, d = _prepared()
    assert c.post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {"mdp_overrides": {"nsteps": "1"}}}).status_code == 422
    assert not list((d / "run").glob("*.mdp"))


def test_other_users_cannot_edit_or_read(on):
    jid, _ = _prepared()
    o = _client(OTHER)
    assert o.post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {}}).status_code == 404
    assert o.get(f"/mdprep/jobs/{jid}/recipe").status_code == 404


def test_unprepared_job_cannot_be_edited(on):
    jid, d = store.new_job(str(USER.id), "prepare", {})
    assert _client().post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {}}).status_code == 409


def test_structure_of_an_inspection_job(on):
    c = _client()
    jid, d = store.new_job(str(USER.id), "inspect", {})
    (d / "1ABC.pdb").write_text("ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00  0.00           N\n")
    r = c.get(f"/mdprep/jobs/{jid}/structure")
    assert r.status_code == 200 and r.json()["format"] == "pdb" and "ALA" in r.json()["text"]
    assert _client(OTHER).get(f"/mdprep/jobs/{jid}/structure").status_code == 404
    pj, _ = _prepared()
    assert c.get(f"/mdprep/jobs/{pj}/structure").status_code == 404  # only inspection jobs


def test_structure_is_404_when_the_flag_is_off(monkeypatch):
    monkeypatch.delenv("METIS_ENABLE_MD_ADVANCED", raising=False)
    jid, d = store.new_job(str(USER.id), "inspect", {})
    (d / "x.pdb").write_text("ATOM")
    assert _client().get(f"/mdprep/jobs/{jid}/structure").status_code == 404
