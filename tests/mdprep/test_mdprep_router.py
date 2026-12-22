import base64
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import router, runner, store, tools
from backend.mdprep.auth import current_user
from backend.mdprep.errors import MdprepError
from backend.mdprep.limits import MAX_ACTIVE_PER_USER
from backend.schemas.interfaces import UserCtx

USER = UserCtx(id=uuid4(), tier="free", email_verified=True)
OTHER = UserCtx(id=uuid4(), tier="free", email_verified=True)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])


def _client(user=USER):
    app = FastAPI()
    app.include_router(router)
    if user is not None:
        app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _finished_prep(user=USER, files=()):
    jid, d = store.new_job(str(user.id), "prepare", {})
    (d / "run").mkdir()
    (d / "run" / "system.top").write_text("top")
    (d / "run" / "run.sh").write_text("#!/bin/bash\n")
    for f in files:
        (d / "run" / f).write_text("x")
    store.update_meta(d, state="done")
    return jid, d


def test_bundle_format_serves_the_engine_folder_and_rejects_unknown_formats():
    import io
    import zipfile

    jid, d = _finished_prep()
    (d / "run" / "CHANGELOG.md").write_text("log")
    (d / "run" / "amber").mkdir()
    (d / "run" / "amber" / "system.prmtop").write_text("p")
    c = _client()
    r = c.get(f"/mdprep/jobs/{jid}/bundle?format=amber")
    assert r.status_code == 200 and "metis_mdprep_amber.zip" in r.headers["content-disposition"]
    assert sorted(zipfile.ZipFile(io.BytesIO(r.content)).namelist()) == ["CHANGELOG.md", "system.prmtop"]
    assert c.get(f"/mdprep/jobs/{jid}/bundle?format=openmm").status_code == 404
    assert c.get(f"/mdprep/jobs/{jid}/bundle?format=../x").status_code == 422


def test_every_route_fails_closed_without_auth():
    c = _client(user=None)
    assert c.get("/mdprep/tools").status_code in (401, 403)
    assert c.post("/mdprep/jobs", json={}).status_code in (401, 403)
    assert c.get(f"/mdprep/jobs/{'0' * 32}").status_code in (401, 403)


def test_main_mounts_router():
    from backend.main import create_app

    assert TestClient(create_app()).get("/mdprep/tools").status_code in (401, 403)


def test_tools_reports_availability():
    r = _client().get("/mdprep/tools")
    assert r.status_code == 200
    assert set(r.json()["available"]) >= {"gromacs", "tleap", "antechamber", "pdb2pqr", "gemmi", "MDAnalysis"}


def test_prepare_without_tools_answers_503_and_names_them(monkeypatch):
    monkeypatch.setattr(tools, "missing", lambda needs: ["tleap"])
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1M17"})
    assert (
        r.status_code == 503
        and r.json()["detail"]["code"] == "tools_missing"
        and "tleap" in r.json()["detail"]["message"]
    )


def _burst(monkeypatch, mode):
    monkeypatch.setenv("METIS_BURST_MODE", mode)


@pytest.mark.parametrize("op", ["prepare", "analyze", "viewer"])
def test_burst_mode_skips_the_api_host_tool_check_for_remote_ops(monkeypatch, op):
    monkeypatch.setattr(tools, "missing", lambda needs: ["tleap"])
    _burst(monkeypatch, "static")
    router_module()._need(tools.PREP_NEEDS, op)  # does not raise: the worker runs the programs


def test_burst_mode_accepts_a_prepare_request_when_the_api_host_has_no_tools(monkeypatch):
    monkeypatch.setattr(tools, "missing", lambda needs: ["tleap", "antechamber"])
    _burst(monkeypatch, "static")
    r = _client().post(
        "/mdprep/jobs", json={"file_b64": base64.b64encode(b"ATOM\n").decode(), "filename": "a.pdb"}
    )
    assert r.status_code != 503


@pytest.mark.parametrize("op", ["prepare", "analyze", "viewer"])
def test_without_burst_mode_missing_tools_still_reject_every_op(monkeypatch, op):
    monkeypatch.setattr(tools, "missing", lambda needs: ["tleap"])
    _burst(monkeypatch, "off")
    with pytest.raises(MdprepError) as e:
        router_module()._need(tools.PREP_NEEDS, op)
    assert e.value.code == "tools_missing"


@pytest.mark.parametrize("op", [None, "inspect"])
def test_ops_that_stay_local_keep_their_check_in_burst_mode(monkeypatch, op):
    monkeypatch.setattr(tools, "missing", lambda needs: ["gemmi"])
    _burst(monkeypatch, "static")
    with pytest.raises(MdprepError) as e:
        router_module()._need(("gemmi",), op)
    assert e.value.code == "tools_missing"


@pytest.mark.parametrize(
    "body", [{}, {"pdb_id": "1M17", "file_b64": "QQ=="}, {"pdb_id": "../etc"}, {"file_b64": "not base64!"}]
)
def test_prepare_rejects_bad_structure_source(body):
    r = _client().post("/mdprep/jobs", json=body)
    assert r.status_code == 422


def test_prepare_rejects_unknown_fields_and_out_of_range_values():
    c = _client()
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "cmd": "rm -rf"}).status_code == 422
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "ph": 99}).status_code == 422
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "prod_ns": 0}).status_code == 422


def test_prepare_queues_a_job_and_stores_the_upload(tmp_path):
    r = _client().post(
        "/mdprep/jobs", json={"file_b64": _b64(b"data_x\n"), "filename": "../../a.pdb", "ligand": "AQ4"}
    )
    assert r.status_code == 202
    d = store.job_dir(str(USER.id), r.json()["id"])
    assert (d / "input.pdb").read_bytes() == b"data_x\n"
    assert store.read_meta(d)["params"]["ligand"] == "AQ4"
    assert "file_b64" not in store.read_meta(d)["params"]


def test_the_job_folder_and_the_upload_are_private_to_the_service_user():
    old = os.umask(0o022)  # the common default; the folder and the user's structure must not depend on it
    try:
        for body in ({"file_b64": _b64(b"data_x\n"), "filename": "a.pdb"}, {"pdb_id": "1M17"}):
            r = _client().post("/mdprep/jobs", json=body)
            assert r.status_code == 202
            d = store.job_dir(str(USER.id), r.json()["id"])
            assert (d.stat().st_mode & 0o777) == 0o700
            if "file_b64" in body:
                assert ((d / "input.pdb").stat().st_mode & 0o777) == 0o600
    finally:
        os.umask(old)


def test_the_synchronous_inspect_route_keeps_its_folder_and_upload_private(monkeypatch):
    monkeypatch.setattr(runner, "_run", lambda op, d: None)  # the child is not what is under test
    old = os.umask(0o022)  # the common default; the user's structure must not depend on it
    try:
        r = _client().post("/mdprep/inspect", json={"file_b64": _b64(b"data_x\n"), "filename": "a.cif"})
    finally:
        os.umask(old)
    assert r.status_code == 200
    d = store.job_dir(str(USER.id), r.json()["id"])
    assert (d.stat().st_mode & 0o777) == 0o700
    assert ((d / "input.cif").stat().st_mode & 0o777) == 0o600


def test_quota_limits_active_jobs():
    c = _client()
    for _ in range(MAX_ACTIVE_PER_USER):
        assert c.post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 202
    r = c.post("/mdprep/jobs", json={"pdb_id": "1M17"})
    assert r.status_code == 429
    assert _client(OTHER).post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 202


def test_job_status_is_owner_scoped_and_hides_params():
    jid = _client().post("/mdprep/jobs", json={"pdb_id": "1M17"}).json()["id"]
    r = _client().get(f"/mdprep/jobs/{jid}")
    assert r.status_code == 200 and r.json()["state"] == "queued" and "params" not in r.json()
    assert _client(OTHER).get(f"/mdprep/jobs/{jid}").status_code == 404
    assert _client().get("/mdprep/jobs/not-an-id").status_code == 404


def test_bundle_only_when_done_and_excludes_uploaded_results():
    jid, d = _finished_prep(files=("prod.xtc",))
    c = _client()
    r = c.get(f"/mdprep/jobs/{jid}/bundle")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    import io
    import zipfile

    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "system.top" in names and "run.sh" in names and "prod.xtc" not in names
    store.update_meta(d, state="running")
    assert c.get(f"/mdprep/jobs/{jid}/bundle").status_code == 409
    assert _client(OTHER).get(f"/mdprep/jobs/{jid}/bundle").status_code == 404


def test_result_upload_is_whitelisted_and_streamed(monkeypatch):
    jid, d = _finished_prep()
    c = _client()
    assert c.put(f"/mdprep/jobs/{jid}/results/prod.xtc", content=b"abc").status_code == 204
    assert (d / "run" / "prod.xtc").read_bytes() == b"abc"
    assert c.put(f"/mdprep/jobs/{jid}/results/evil.sh", content=b"abc").status_code == 422
    assert c.put(f"/mdprep/jobs/{jid}/results/..%2Frun.sh", content=b"abc").status_code in (404, 422)
    assert (d / "run" / "run.sh").read_text() == "#!/bin/bash\n"
    assert _client(OTHER).put(f"/mdprep/jobs/{jid}/results/prod.xtc", content=b"abc").status_code == 404


def test_result_upload_cap(monkeypatch):
    monkeypatch.setitem(router_module().RESULT_FILES, "em.gro", 10)
    jid, d = _finished_prep()
    r = _client().put(f"/mdprep/jobs/{jid}/results/em.gro", content=b"x" * 11)
    assert r.status_code == 413
    assert not (d / "run" / "em.gro").exists() and not (d / "run" / "em.gro.part").exists()


def router_module():
    import importlib

    return importlib.import_module("backend.mdprep.router")


def test_analysis_needs_all_three_files_then_queues():
    jid, d = _finished_prep(files=("prod.xtc", "prod.tpr"))
    c = _client()
    r = c.post(f"/mdprep/jobs/{jid}/analysis", json={})
    assert r.status_code == 409 and "em.gro" in r.json()["detail"]["message"]
    (d / "run" / "em.gro").write_text("x")
    r = c.post(f"/mdprep/jobs/{jid}/analysis", json={"max_frames": 100})
    assert r.status_code == 202
    ad = store.job_dir(str(USER.id), r.json()["id"])
    assert store.read_meta(ad)["params"] == {"prep_job": jid, "max_frames": 100}
    assert _client(OTHER).post(f"/mdprep/jobs/{jid}/analysis", json={}).status_code == 404


def test_report_served_as_plain_markdown_when_done():
    jid, d = store.new_job(str(USER.id), "analyze", {})
    c = _client()
    assert c.get(f"/mdprep/jobs/{jid}/report").status_code == 409
    (d / "analysis").mkdir()
    (d / "analysis" / "report.md").write_text("# Report\n")
    store.update_meta(d, state="done")
    r = c.get(f"/mdprep/jobs/{jid}/report")
    assert (
        r.status_code == 200
        and r.headers["content-type"].startswith("text/markdown")
        and r.text == "# Report\n"
    )


def test_ligand_and_chain_inputs_are_validated():
    c = _client()
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "ligand": "AQ4; rm"}).status_code == 422
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "chains": ["A", "../"]}).status_code == 422
    assert (
        c.post("/mdprep/jobs", json={"pdb_id": "1M17", "ligand": "AQ4", "chains": ["A"]}).status_code == 202
    )


def test_simulation_is_off_by_default_and_owner_scoped(monkeypatch):
    jid, d = _finished_prep()
    monkeypatch.delenv("METIS_MD_RUN", raising=False)
    c = _client()
    assert c.get(f"/mdprep/jobs/{jid}/simulation").json()["status"] == "idle"
    r = c.post(f"/mdprep/jobs/{jid}/simulation")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "run_disabled"
    assert c.post(f"/mdprep/jobs/{jid}/simulation/stop").status_code == 409
    assert _client(OTHER).get(f"/mdprep/jobs/{jid}/simulation").status_code == 404
    assert _client(OTHER).post(f"/mdprep/jobs/{jid}/simulation").status_code == 404


def test_viewer_needs_the_three_files_then_queues():
    jid, d = _finished_prep(files=("prod.xtc",))
    c = _client()
    assert c.post(f"/mdprep/jobs/{jid}/viewer").status_code == 409
    for n in ("prod.tpr", "em.gro"):
        (d / "run" / n).write_text("x")
    r = c.post(f"/mdprep/jobs/{jid}/viewer")
    assert r.status_code == 202
    assert store.read_meta(store.job_dir(str(USER.id), r.json()["id"]))["kind"] == "viewer"
    assert _client(OTHER).post(f"/mdprep/jobs/{jid}/viewer").status_code == 404


def test_viewer_files_served_only_when_done():
    vid, d = store.new_job(str(USER.id), "viewer", {})
    c = _client()
    assert c.get(f"/mdprep/jobs/{vid}/viewer/traj.pdb").status_code == 409
    (d / "viewer").mkdir()
    (d / "viewer" / "traj.pdb").write_text("MODEL 1\nENDMDL\n")
    store.update_meta(d, state="done", result={"frames": 1, "times_ns": [0.0], "atoms": 0})
    assert c.get(f"/mdprep/jobs/{vid}/viewer/traj.pdb").text.startswith("MODEL")
    assert c.get(f"/mdprep/jobs/{vid}/viewer/info").json()["frames"] == 1
    assert _client(OTHER).get(f"/mdprep/jobs/{vid}/viewer/traj.pdb").status_code == 404


def test_report_data_figures_and_zip():
    aid, d = store.new_job(str(USER.id), "analyze", {})
    out = d / "analysis"
    out.mkdir()
    (out / "report.json").write_text('{"verdict": {"headline": "ok"}}')
    (out / "report.md").write_text("# R\n")
    (out / "01_ligand_pose.png").write_bytes(b"\x89PNG")
    (out / "secret.txt").write_text("no")
    store.update_meta(d, state="done")
    c = _client()
    j = c.get(f"/mdprep/jobs/{aid}/report.json").json()
    assert j["report"]["verdict"]["headline"] == "ok" and j["figures"] == ["01_ligand_pose.png"]
    assert c.get(f"/mdprep/jobs/{aid}/figures/01_ligand_pose.png").content == b"\x89PNG"
    assert c.get(f"/mdprep/jobs/{aid}/figures/02_protein.png").status_code == 404
    assert c.get(f"/mdprep/jobs/{aid}/figures/secret.txt").status_code == 422
    import io
    import zipfile

    names = zipfile.ZipFile(io.BytesIO(c.get(f"/mdprep/jobs/{aid}/report.zip").content)).namelist()
    assert sorted(names) == ["01_ligand_pose.png", "report.json", "report.md"]
    assert _client(OTHER).get(f"/mdprep/jobs/{aid}/report.json").status_code == 404


def test_files_lists_what_the_analysis_needs():
    jid, d = _finished_prep(files=("prod.xtc",))
    c = _client()
    r = c.get(f"/mdprep/jobs/{jid}/files").json()
    assert r["needed"] == ["prod.xtc", "prod.tpr", "em.gro"] and r["present"] == ["prod.xtc"]
    assert _client(OTHER).get(f"/mdprep/jobs/{jid}/files").status_code == 404


def _rmod():
    import importlib

    return importlib.import_module("backend.mdprep.router")


def test_pdb_id_is_downloaded_on_the_api_host_and_staged_for_the_worker(monkeypatch):
    monkeypatch.setenv("METIS_DOCKPREP_FETCH", "1")
    calls = []

    def fake_download(pid):
        calls.append(pid)
        return b"data_1M17\n", {"AQ4": b"data_AQ4\n"}

    monkeypatch.setattr(_rmod(), "download_entry", fake_download)
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1m17"})
    assert r.status_code == 202 and calls == ["1m17"]
    d = store.job_dir(str(USER.id), r.json()["id"])
    assert (d / "input.cif").read_bytes() == b"data_1M17\n" and (d / "comp_AQ4.cif").read_bytes() == b"data_AQ4\n"


def test_pdb_id_is_left_to_the_job_when_fetching_is_off(monkeypatch):
    monkeypatch.setenv("METIS_DOCKPREP_FETCH", "0")
    monkeypatch.setattr(_rmod(), "download_entry", lambda pid: pytest.fail("must not download with fetching off"))
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1M17"})
    assert r.status_code == 202
    assert not (store.job_dir(str(USER.id), r.json()["id"]) / "input.cif").exists()


def test_a_failed_download_leaves_no_job_folder(monkeypatch):
    monkeypatch.setenv("METIS_DOCKPREP_FETCH", "1")

    def boom(pid):
        raise MdprepError("fetch_failed", "Structure could not be fetched.", 502)

    monkeypatch.setattr(_rmod(), "download_entry", boom)
    c = _client()
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 502
    assert store.count_jobs(str(USER.id)) == 0
