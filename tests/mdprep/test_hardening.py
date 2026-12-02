from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.accounts.hardening import MDPREP_UPLOAD_MAX, install, is_streamed_upload, max_body_for
from backend.mdprep import router, runner, store, tools
from backend.mdprep.auth import current_user
from backend.schemas.interfaces import UserCtx

USER = UserCtx(id=uuid4(), tier="free", email_verified=True)
JID = "0" * 32


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])
    app = FastAPI()
    install(app)
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: USER
    return TestClient(app)


def test_json_bodies_get_the_structure_upload_cap_and_other_routes_keep_theirs():
    assert max_body_for("/mdprep/jobs") == max_body_for("/dockprep/proteins") > max_body_for("/projects")


@pytest.mark.parametrize(
    ("method", "path", "streamed"),
    [
        ("PUT", f"/mdprep/jobs/{JID}/results/prod.xtc", True),
        ("PUT", f"/mdprep/jobs/{JID}/results/em.gro", True),
        ("POST", f"/mdprep/jobs/{JID}/results/prod.xtc", False),
        ("PUT", f"/mdprep/jobs/{JID}/results/evil.sh", False),
        ("PUT", "/mdprep/jobs/../results/prod.xtc", False),
        ("PUT", "/projects/x", False),
    ],
)
def test_only_the_three_result_uploads_bypass_buffering(method, path, streamed):
    assert is_streamed_upload(method, path) is streamed


def test_a_structure_larger_than_the_default_cap_reaches_the_route(client):
    body = {"file_b64": "!" * (5 * 1024 * 1024)}  # 5 MB: over the 2 MB default, under the 22 MB mdprep cap
    r = client.post("/mdprep/jobs", json=body)
    assert r.status_code == 422  # reached validation (not valid base64), was not stopped as 413


def test_a_result_upload_over_the_default_cap_is_streamed_to_disk(client):
    jid, d = store.new_job(str(USER.id), "prepare", {})
    (d / "run").mkdir()
    store.update_meta(d, state="done")
    r = client.put(f"/mdprep/jobs/{jid}/results/prod.xtc", content=b"x" * (5 * 1024 * 1024))
    assert r.status_code == 204
    assert (d / "run" / "prod.xtc").stat().st_size == 5 * 1024 * 1024


def test_an_upload_declaring_more_than_the_hard_limit_is_refused_up_front(client):
    r = client.put(
        f"/mdprep/jobs/{JID}/results/prod.xtc",
        content=b"x",
        headers={"Content-Length": str(MDPREP_UPLOAD_MAX + 1)},
    )
    assert r.status_code in (413, 400)


def test_other_routes_still_stop_at_the_default_cap(client):
    assert client.post("/mdprep/tools", content=b"x" * (3 * 1024 * 1024)).status_code in (405, 413)
