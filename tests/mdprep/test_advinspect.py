"""Advanced inspection: PROPKA summary parsing, state suggestions, the job route. The real propka run is in test_advinspect_real."""

import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import advinspect, router, runner, store, tools
from backend.mdprep.auth import current_user
from backend.schemas.interfaces import UserCtx

SUMMARY = """junk
SUMMARY OF THIS PREDICTION
       Group      pKa  model-pKa   ligand atom-type
   ASP 737 A     4.06       3.80
   ASP 872 A     7.59       3.80
   HIS 749 A     6.10       6.50
   LYS  12 B     9.20      10.50
   CYS  80 A     8.90       9.00
   N+  672 A     8.00       8.00
   TYR 800 A    10.50      10.00
"""


def test_parse_summary_keeps_only_titratable_groups_and_suggests_states():
    rows = {(r["chain"], r["resnum"]): r for r in advinspect.parse_summary(SUMMARY, 7.0)}
    assert set(rows) == {("A", 737), ("A", 872), ("A", 749), ("B", 12), ("A", 80)}
    assert rows[("A", 737)]["state"] == "ASP" and not rows[("A", 737)]["shifted"]
    assert rows[("A", 872)]["state"] == "ASH" and rows[("A", 872)]["shifted"]  # a buried aspartate whose pKa is above the pH
    assert rows[("A", 749)]["state"] == "HIE" and rows[("B", 12)]["state"] == "LYS"
    assert rows[("A", 80)]["state"] == "CYS"


def test_no_summary_gives_nothing():
    assert advinspect.parse_summary("nothing here", 7.0) == []


USER = UserCtx(id=uuid4(), tier="free", email_verified=True)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])


def _client():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: USER
    return TestClient(app)


def test_route_is_404_when_the_flag_is_off(monkeypatch):
    monkeypatch.delenv("METIS_ENABLE_MD_ADVANCED", raising=False)
    assert _client().post("/mdprep/advinspect", json={"pdb_id": "1M17"}).status_code == 404


def test_route_makes_a_job_with_validated_params(monkeypatch):
    monkeypatch.setenv("METIS_ENABLE_MD_ADVANCED", "1")
    r = _client().post("/mdprep/advinspect", json={"pdb_id": "1m17", "chains": ["A"], "ph": 6.5})
    assert r.status_code == 202
    meta = store.read_meta(store.job_dir(str(USER.id), r.json()["id"]))
    assert meta["kind"] == "advinspect" and meta["params"]["pdb_id"] == "1M17" and meta["params"]["ph"] == 6.5
    for bad in ({"pdb_id": "1M17", "ph": 20}, {"pdb_id": "1M17", "chains": ["../x"]}, {"pdb_id": "1M17", "extra": 1}):
        assert _client().post("/mdprep/advinspect", json=bad).status_code == 422


def test_op_is_registered_everywhere_the_prepare_ops_are():
    from backend.burst import runtime, worker_service
    from backend.mdprep import worker

    assert "advinspect" in worker.OPS and "advinspect" in runner.TIMEOUTS
    assert "advinspect" in runtime.REMOTE_OPS and "advinspect" in worker_service.OPS["mdprep"]


@pytest.mark.skipif(shutil.which("propka3") is None, reason="propka is not installed")
def test_real_propka_on_the_fixture(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).parents[1] / "dockprep"))
    from _fixtures import build_1m17_like

    (tmp_path / "input.pdb").write_text(build_1m17_like())
    store_meta = {"pdb_id": "", "ph": 7.0}
    out = advinspect.run(tmp_path, store_meta)
    assert out["titratable"] and {r["resname"] for r in out["titratable"]} <= advinspect.GROUPS
    assert all(r["state"] for r in out["titratable"])
