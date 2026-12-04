"""DELETE /mdprep/jobs/{id}: users delete their own jobs; running work blocks it; nothing of another user is reachable."""

import json
import time
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import router, runner, simulation, store, tools
from backend.mdprep.auth import current_user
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


def _job(user=USER, kind="prepare", state="done", params=None):
    jid, d = store.new_job(str(user.id), kind, params or {})
    (d / "run").mkdir()
    (d / "run" / "run.sh").write_text("#!/bin/bash\n")
    store.update_meta(d, state=state)
    return jid, d


def test_delete_removes_the_job_and_frees_the_slot():
    jid, d = _job()
    assert store.count_jobs(str(USER.id)) == 1
    r = _client().delete(f"/mdprep/jobs/{jid}")
    assert r.status_code == 204 and not d.exists()
    assert store.count_jobs(str(USER.id)) == 0
    assert _client().get(f"/mdprep/jobs/{jid}").status_code == 404
    assert _client().delete(f"/mdprep/jobs/{jid}").status_code == 404  # already gone


def test_delete_also_removes_the_analysis_and_viewer_jobs_made_from_it():
    jid, d = _job()
    a, ad = _job(kind="analyze", params={"prep_job": jid})
    v, vd = _job(kind="viewer", params={"prep_job": jid})
    other, od = _job(kind="analyze", params={"prep_job": "f" * 32})  # a different prep job stays
    assert _client().delete(f"/mdprep/jobs/{jid}").status_code == 204
    assert not d.exists() and not ad.exists() and not vd.exists() and od.exists()


@pytest.mark.parametrize("state", ["queued", "running"])
def test_a_job_that_is_queued_or_running_cannot_be_deleted(state):
    jid, d = _job(state=state)
    r = _client().delete(f"/mdprep/jobs/{jid}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "busy" and d.exists()


def test_a_running_analysis_blocks_deleting_its_prep_job_and_nothing_is_removed():
    jid, d = _job()
    a, ad = _job(kind="analyze", state="running", params={"prep_job": jid})
    r = _client().delete(f"/mdprep/jobs/{jid}")
    assert r.status_code == 409 and d.exists() and ad.exists()


def test_a_running_simulation_blocks_delete_until_it_is_stopped(monkeypatch):
    jid, d = _job()
    monkeypatch.setattr(simulation, "_running", lambda p: True)
    r = _client().delete(f"/mdprep/jobs/{jid}")
    assert r.status_code == 409 and "Stop it first" in r.json()["detail"]["message"] and d.exists()
    monkeypatch.setattr(simulation, "_running", lambda p: False)
    (d / "run_state.json").write_text(json.dumps({"pid": 1, "started": time.time(), "stop": True}))
    assert _client().delete(f"/mdprep/jobs/{jid}").status_code == 204 and not d.exists()


def test_another_users_job_is_not_found_and_stays():
    jid, d = _job(user=OTHER)
    assert _client().delete(f"/mdprep/jobs/{jid}").status_code == 404 and d.exists()


@pytest.mark.parametrize("bad", ["x", "../etc", "0" * 31, "G" * 32])
def test_bad_ids_are_404_and_touch_nothing(bad):
    jid, d = _job()
    assert _client().delete(f"/mdprep/jobs/{bad}").status_code in (404, 422) and d.exists()


def test_delete_requires_a_session():
    jid, _ = _job()
    assert _client(user=None).delete(f"/mdprep/jobs/{jid}").status_code in (401, 403)
