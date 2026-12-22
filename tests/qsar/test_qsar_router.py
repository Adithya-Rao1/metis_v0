"""/qsar routes with a stub runner: contract shapes, error codes, isolation between users, quotas, the feature flag,
auth on every route, account deletion. (The real worker is exercised in test_qsar_lifecycle.py.)"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from qsar_support import b64, csv_body, csv_text, synthetic_rows

from backend.accounts import hooks
from backend.qsar import chembl, limits, ratelimit, router, runner, store
from backend.qsar.auth import current_user
from backend.qsar.errors import QsarError
from backend.schemas.interfaces import UserCtx

A, B = uuid4(), uuid4()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "qsar"))
    monkeypatch.delenv("METIS_QSAR_FETCH", raising=False)
    submitted = []
    monkeypatch.setattr(runner, "submit", submitted.append)
    monkeypatch.setattr(runner, "has_room", lambda: True)
    return submitted


@pytest.fixture
def submitted(isolated):
    return isolated


def _app():
    app = FastAPI()
    app.include_router(router)

    def who(x_test_user: str | None = Header(default=None)):
        if not x_test_user:
            raise HTTPException(401, "not_authenticated")
        return UserCtx(id=UUID(x_test_user), tier="free", email_verified=True)

    app.dependency_overrides[current_user] = who
    app.dependency_overrides[ratelimit.qsar_limit] = lambda: None
    app.dependency_overrides[ratelimit.qsar_predict_limit] = lambda: None
    return app


class C:
    """Test client that acts as one user."""

    def __init__(self, uid=A):
        self.c = TestClient(_app())
        self.h = {"x-test-user": str(uid)}

    def get(self, p, **k):
        return self.c.get("/qsar" + p, headers=self.h, **k)

    def post(self, p, body, **k):
        raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
        return self.c.post(
            "/qsar" + p, content=raw, headers={**self.h, "content-type": "application/json"}, **k
        )

    def delete(self, p):
        return self.c.delete("/qsar" + p, headers=self.h)


TEST_CSV = (
    "smiles,y,pred,lo,hi,similarity,in_domain\n"
    "CCO,5.1,5.3,4.6,6.0,0.8,True\n"
    "CCN,6.2,5.9,5.2,6.6,0.2,False\n"
    "CCC,nan,5.0,4.0,6.0,0.5,True\n"
)
METRICS = {
    "best_model": "rf",
    "models": [
        {"model": "mean", "cv_rmse": 1.1, "test_rmse": 1.2},
        {"model": "rf", "cv_rmse": 0.7, "test_rmse": 0.8},
    ],
}


def _detail(r):
    d = r.json()["detail"]
    assert set(d) == {"code", "message"}
    return d


def _finished(uid=A, attribution=None, **meta):
    jid, d = store.new_job(str(uid), {"source": "csv", "preset": "fast"})
    (d / "run").mkdir()
    (d / "run" / "report.md").write_text("# QSAR model report\n\nbody\n")
    (d / "run" / "fig_parity.png").write_bytes(b"\x89PNG parity")
    (d / "run" / "fig_models.png").write_bytes(b"\x89PNG models")
    (d / "run" / "model.joblib").write_bytes(b"not used here")
    (d / "run" / "test_predictions.csv").write_text(TEST_CSV)
    (d / "run" / "metrics.json").write_text(json.dumps(METRICS))
    result = {"n_train": 100, "n_test": 20, "metrics": {}, "attribution": attribution}
    store.update_meta(d, state="done", result=result, attribution=attribution, n_rows=120, **meta)
    return jid, d


# ----------------------------------------------------------------------------------------------- contract


def test_create_job_returns_202_with_a_32_hex_id_and_the_job_is_queued(submitted):
    c = C()
    r = c.post("/jobs", csv_body())
    assert r.status_code == 202 and set(r.json()) == {"id"} and len(r.json()["id"]) == 32
    assert len(submitted) == 1 and submitted[0].name == r.json()["id"]
    j = c.get(f"/jobs/{r.json()['id']}").json()
    assert j == {"id": r.json()["id"], "state": "queued"}
    staged = (submitted[0] / "input.csv").read_text()
    assert staged.startswith("smiles,value\n") and "secret note" not in staged  # other columns are not stored
    meta = store.read_meta(submitted[0])["params"]
    assert meta["preset"] == "fast" and meta["split"] == "scaffold" and meta["value_unit"] == "nM"


def test_the_uploaded_table_is_private_to_the_service_user(submitted):
    old = os.umask(0o022)  # the common default; the user's measurements must not depend on it
    try:
        assert C().post("/jobs", csv_body()).status_code == 202
    finally:
        os.umask(old)
    d = submitted[0]
    assert (d.stat().st_mode & 0o777) == 0o700 and ((d / "input.csv").stat().st_mode & 0o777) == 0o600


def test_list_jobs_newest_first_with_the_documented_fields():
    c = C()
    first = c.post("/jobs", csv_body(preset="standard")).json()["id"]
    time.sleep(0.01)
    second = c.post("/jobs", csv_body()).json()["id"]
    store.update_meta(store.job_dir(str(A), first), state="done", n_rows=321)
    jobs = c.get("/jobs").json()["jobs"]
    assert [j["id"] for j in jobs] == [second, first]
    assert set(jobs[0]) == {"id", "state", "created", "source", "preset"} and jobs[0]["preset"] == "fast"
    assert jobs[1]["n_rows"] == 321 and jobs[1]["preset"] == "standard" and jobs[1]["source"] == "csv"
    assert C(B).get("/jobs").json() == {"jobs": []}


def test_running_job_reports_its_stage_and_a_failed_job_its_error():
    c = C()
    jid = c.post("/jobs", csv_body()).json()["id"]
    d = store.job_dir(str(A), jid)
    store.update_meta(d, state="running", stage="training")
    assert c.get(f"/jobs/{jid}").json() == {"id": jid, "state": "running", "stage": "training"}
    store.update_meta(d, state="failed", error_code="too_few", error="Too few.")
    assert c.get(f"/jobs/{jid}").json() == {
        "id": jid,
        "state": "failed",
        "error_code": "too_few",
        "error": "Too few.",
    }


def test_done_job_returns_the_result_object():
    jid, _ = _finished()
    j = C().get(f"/jobs/{jid}").json()
    assert j["state"] == "done" and j["result"]["n_train"] == 100 and "model_sha256" not in json.dumps(j)


@pytest.mark.parametrize(
    "body,status,code",
    [
        ("not json", 422, "bad_request"),
        ({"source": "zip"}, 422, "bad_request"),
        ({"source": "csv", "csv_b64": "x", "unknown_field": 1}, 422, "bad_request"),
        (csv_body(preset="turbo"), 422, "bad_request"),
        (csv_body(split="random"), 422, "bad_request"),
        (csv_body(value_unit="mM"), 422, "bad_request"),
        (csv_body(csv_b64=None), 422, "bad_request"),
        (csv_body(smiles_col=None), 422, "bad_request"),
        (csv_body(csv_b64="%%%not-base64"), 422, "bad_csv"),
        (csv_body(csv_b64=b64("SMILES,IC50\nCCO,5\n")), 422, "bad_csv"),
        (csv_body(value_col="missing"), 422, "bad_csv"),
        (csv_body(csv_b64=b64("SMILES,IC50\n" + "CCO,5\n" * (limits.MAX_ROWS + 1))), 413, "too_large"),
        (
            csv_body(csv_b64=b64(b"x" * (limits.MAX_CSV_BYTES + 100_000))),
            413,
            "too_large",
        ),  # just over the byte cap
    ],
)
def test_rejections_use_the_documented_error_shape_and_leave_no_folder(body, status, code):
    c = C()
    r = c.post("/jobs", body)
    assert r.status_code == status and _detail(r)["code"] == code
    assert store.count_jobs(str(A)) == 0  # validation happens before any folder exists


def test_chembl_request_is_refused_when_switched_off(monkeypatch):
    monkeypatch.setenv("METIS_QSAR_FETCH", "0")
    r = C().post("/jobs", {"source": "chembl", "chembl_target": "CHEMBL203"})
    assert r.status_code == 503 and _detail(r)["code"] == "fetch_disabled"
    assert store.count_jobs(str(A)) == 0


def test_bad_chembl_requests(monkeypatch):
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")
    c = C()
    for bad in ("CHEMBL203/../x", "chembl", "", "CHEMBL203;DROP"):
        r = c.post("/jobs", {"source": "chembl", "chembl_target": bad})
        assert r.status_code == 422 and _detail(r)["code"] == "bad_target"
    r = c.post("/jobs", {"source": "chembl", "chembl_target": "CHEMBL203", "activity_type": "Potency"})
    assert r.status_code == 422 and _detail(r)["code"] == "bad_request"
    assert store.count_jobs(str(A)) == 0


def test_a_chembl_job_is_queued_when_fetching_is_on(monkeypatch, submitted):
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")
    calls = []
    monkeypatch.setattr(ratelimit, "fetch_limit", lambda request, user: calls.append(str(user.id)))
    r = C().post("/jobs", {"source": "chembl", "chembl_target": "chembl203", "activity_type": "Ki"})
    assert r.status_code == 202 and calls == [str(A)]
    p = store.read_meta(submitted[0])["params"]
    assert p["chembl_target"] == "CHEMBL203" and p["activity_type"] == "Ki" and p["source"] == "chembl"


def test_csv_jobs_never_spend_the_fetch_budget(monkeypatch):
    monkeypatch.setattr(ratelimit, "fetch_limit", lambda *a: pytest.fail("fetch bucket used by a csv job"))
    assert C().post("/jobs", csv_body()).status_code == 202


def test_the_fetch_budget_is_checked_only_after_the_request_is_valid(monkeypatch):
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")
    monkeypatch.setattr(
        ratelimit, "fetch_limit", lambda *a: pytest.fail("bad request spent the fetch bucket")
    )
    assert C().post("/jobs", {"source": "chembl", "chembl_target": "nope"}).status_code == 422


def test_error_bodies_never_echo_input():
    sentinel = "ZZSENTINELQQ"
    c = C()
    for body in (
        csv_body(smiles_col=sentinel),
        csv_body(csv_b64=b64(f"{sentinel},IC50\nCCO,x\n")),
        {"source": sentinel},
        {"source": "chembl", "chembl_target": sentinel},
    ):
        r = c.post("/jobs", body)
        assert r.status_code >= 400 and sentinel not in r.text


# ----------------------------------------------------------------------------------------------- quotas


def test_active_job_quota_job_limit_and_storage_quota(monkeypatch):
    c = C()
    for _ in range(limits.MAX_ACTIVE_PER_USER):
        assert c.post("/jobs", csv_body()).status_code == 202
    r = c.post("/jobs", csv_body())
    assert r.status_code == 429 and _detail(r)["code"] == "quota"
    assert C(B).post("/jobs", csv_body()).status_code == 202  # per user, not global
    n = store.count_jobs(str(A))
    assert n == limits.MAX_ACTIVE_PER_USER  # the refused request left nothing behind

    monkeypatch.setattr(limits, "MAX_ACTIVE_PER_USER", 10**6)
    monkeypatch.setattr(limits, "MAX_JOBS_PER_USER", n)
    r = c.post("/jobs", csv_body())
    assert r.status_code == 429 and _detail(r)["code"] == "job_limit"
    monkeypatch.setattr(limits, "MAX_JOBS_PER_USER", 10**6)
    monkeypatch.setattr(limits, "MAX_USER_BYTES", 1)
    r = c.post("/jobs", csv_body())
    assert r.status_code == 429 and _detail(r)["code"] == "storage_quota"


def test_a_finished_job_frees_the_active_slot():
    c = C()
    ids = [c.post("/jobs", csv_body()).json()["id"] for _ in range(limits.MAX_ACTIVE_PER_USER)]
    store.update_meta(store.job_dir(str(A), ids[0]), state="done")
    assert c.post("/jobs", csv_body()).status_code == 202


def test_full_queue_is_503_busy_and_leaves_no_folder(monkeypatch):
    monkeypatch.setattr(runner, "has_room", lambda: False)
    r = C().post("/jobs", csv_body())
    assert r.status_code == 503 and _detail(r)["code"] == "busy" and store.count_jobs(str(A)) == 0


def test_a_refused_submit_removes_the_folder(monkeypatch):
    def refuse(d):
        raise QsarError("busy", "The queue is full; try again later.", 503)

    monkeypatch.setattr(runner, "submit", refuse)
    r = C().post("/jobs", csv_body())
    assert r.status_code == 503 and store.count_jobs(str(A)) == 0


# ----------------------------------------------------------------------------------------------- isolation


def test_other_users_and_unknown_ids_get_the_same_404():
    jid, _ = _finished(A, attribution="x")
    me, them = C(A), C(B)
    paths = [
        ("get", f"/jobs/{jid}"),
        ("get", f"/jobs/{jid}/report.md"),
        ("get", f"/jobs/{jid}/figure/fig_parity.png"),
        ("get", f"/jobs/{jid}/data"),
        ("delete", f"/jobs/{jid}"),
    ]
    unknown = uuid4().hex
    for verb, path in paths:
        mine = getattr(me, verb)(path)
        assert mine.status_code in (200, 204)  # the owner can (delete last in the list)
        r = getattr(them, verb)(path)
        u = getattr(them, verb)(path.replace(jid, unknown))
        bad = getattr(them, verb)(path.replace(jid, "../../etc"))
        assert r.status_code == u.status_code == 404
        assert r.json() == u.json() == {"detail": {"code": "not_found", "message": "Job not found."}}
        assert bad.status_code in (404, 405) or bad.json()["detail"]["code"] == "not_found"
    jid2, _ = _finished(A)
    r = them.post(f"/jobs/{jid2}/predict", {"smiles": ["CCO"]})
    u = them.post(f"/jobs/{unknown}/predict", {"smiles": ["CCO"]})
    assert r.status_code == u.status_code == 404 and r.json() == u.json()
    assert them.get("/jobs").json() == {"jobs": []}


def test_delete_removes_the_folder_and_kills_a_running_child():
    c = C()
    jid, d = _finished()
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)  # noqa: S603
    runner._procs[d] = victim
    try:
        assert c.delete(f"/jobs/{jid}").status_code == 204
        assert not d.exists() and c.get(f"/jobs/{jid}").status_code == 404
        assert victim.wait(timeout=5) != 0  # it was killed, not left to run
    finally:
        runner._procs.pop(d, None)
        victim.kill()
    assert c.delete(f"/jobs/{jid}").status_code == 404


# ----------------------------------------------------------------------------------------------- downloads


def test_report_and_figures_have_the_right_types_and_headers():
    jid, _ = _finished()
    c = C()
    r = c.get(f"/jobs/{jid}/report.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert r.headers["x-content-type-options"] == "nosniff" and "QSAR model report" in r.text
    for name in ("fig_parity", "fig_models"):
        f = c.get(f"/jobs/{jid}/figure/{name}.png")
        assert f.status_code == 200 and f.headers["content-type"] == "image/png"
        assert f.headers["x-content-type-options"] == "nosniff" and f.content.startswith(b"\x89PNG")
    for bad in ("model", "..%2f..%2fmeta", "fig_parity.png", "report"):
        assert c.get(f"/jobs/{jid}/figure/{bad}.png").status_code in (404, 422)


def test_data_route_returns_the_test_points_and_model_scores_for_the_owner():
    jid, d = _finished()
    r = C().get(f"/jobs/{jid}/data")
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == {"test", "models"}
    assert body["test"] == [
        {"smiles": "CCO", "y": 5.1, "pred": 5.3, "lo": 4.6, "hi": 6.0, "similarity": 0.8, "in_domain": True},
        {"smiles": "CCN", "y": 6.2, "pred": 5.9, "lo": 5.2, "hi": 6.6, "similarity": 0.2, "in_domain": False},
    ]
    assert body["models"] == [
        {"name": "mean", "cv_rmse": 1.1, "test_rmse": 1.2, "selected": False},
        {"name": "rf", "cv_rmse": 0.7, "test_rmse": 0.8, "selected": True},
    ]
    assert str(d) not in r.text


def test_data_route_omits_missing_columns_and_caps_the_list(monkeypatch):
    jid, d = _finished()
    (d / "run" / "test_predictions.csv").write_text("smiles,y,pred\n" + "CCO,5.0,5.1\n" * 10)
    monkeypatch.setattr(limits, "MAX_DATA_POINTS", 4)
    rows = C().get(f"/jobs/{jid}/data").json()["test"]
    assert len(rows) == 4 and rows[0] == {
        "smiles": "CCO",
        "y": 5.0,
        "pred": 5.1,
        "lo": None,
        "hi": None,
        "similarity": None,
        "in_domain": None,
    }


def test_data_route_is_404_for_another_user_and_for_a_missing_job():
    jid, _ = _finished(A)
    for r in (C(B).get(f"/jobs/{jid}/data"), C(A).get(f"/jobs/{uuid4().hex}/data")):
        assert r.status_code == 404 and _detail(r)["code"] == "not_found"


def test_data_route_is_404_when_a_result_file_is_missing_or_malformed():
    jid, d = _finished()
    (d / "run" / "metrics.json").write_text("{not json")
    assert C().get(f"/jobs/{jid}/data").status_code == 404
    (d / "run" / "metrics.json").unlink()
    assert C().get(f"/jobs/{jid}/data").status_code == 404


def test_data_route_before_the_job_is_done_is_409():
    c = C()
    jid = c.post("/jobs", csv_body()).json()["id"]
    r = c.get(f"/jobs/{jid}/data")
    assert r.status_code == 409 and _detail(r)["code"] == "not_ready"


def test_downloads_before_the_job_is_done_are_409():
    c = C()
    jid = c.post("/jobs", csv_body()).json()["id"]
    for p in (f"/jobs/{jid}/report.md", f"/jobs/{jid}/figure/fig_parity.png"):
        r = c.get(p)
        assert r.status_code == 409 and _detail(r)["code"] == "not_ready"
    r = c.post(f"/jobs/{jid}/predict", {"smiles": ["CCO"]})
    assert r.status_code == 409


def test_chembl_attribution_is_always_in_the_report_even_if_the_file_lacks_it():
    att = chembl.attribution("CHEMBL203", "IC50", "ChEMBL_34", "2026-12-03")
    jid, d = _finished(attribution=att)
    text = C().get(f"/jobs/{jid}/report.md").text
    assert att in text and "CC BY-SA 3.0" in text
    (d / "run" / "report.md").write_text("# r\n\n" + att + "\n")  # already there: not duplicated
    assert C().get(f"/jobs/{jid}/report.md").text.count("CHEMBL203") == 1
    plain, _ = _finished()
    assert "CC BY-SA" not in C().get(f"/jobs/{plain}/report.md").text


# ----------------------------------------------------------------------------------------------- predict


def test_predict_returns_the_documented_shape_and_attribution(monkeypatch):
    att = chembl.attribution("CHEMBL203", "IC50", None, "2026-12-03")
    jid, _ = _finished(attribution=att)
    rows = [
        {
            "smiles": "CCO",
            "canonical": "CCO",
            "prediction": 6.1,
            "lower": 5.0,
            "upper": 7.2,
            "in_domain": True,
            "nearest_similarity": 0.8,
            "note": None,
        }
    ]
    seen = {}

    def fake(owner, job, smiles):
        seen.update(owner=owner, job=job, smiles=smiles)
        return rows

    monkeypatch.setattr(runner, "run_predict", fake)
    r = C().post(f"/jobs/{jid}/predict", {"smiles": ["CCO"]})
    assert r.status_code == 200 and r.json() == {"predictions": rows, "attribution": att}
    assert seen == {"owner": str(A), "job": jid, "smiles": ["CCO"]}
    plain, _ = _finished()
    assert "attribution" not in C().post(f"/jobs/{plain}/predict", {"smiles": ["CCO"]}).json()


@pytest.mark.parametrize(
    "smiles",
    [
        [],
        ["CCO"] * (limits.MAX_PREDICT_SMILES + 1),
        ["C" * (limits.MAX_SMILES_LEN + 1)],
        ["CCO\nCCN"],
        ["Cé"],
        [" "],
        [""],
    ],
)
def test_predict_input_is_validated_before_any_child_starts(monkeypatch, smiles):
    monkeypatch.setattr(runner, "run_predict", lambda *a: pytest.fail("child started for bad input"))
    jid, _ = _finished()
    r = C().post(f"/jobs/{jid}/predict", {"smiles": smiles})
    assert r.status_code == 422 and _detail(r)["code"] in ("bad_request", "bad_smiles")


def test_predict_exactly_at_the_cap_is_accepted(monkeypatch):
    monkeypatch.setattr(runner, "run_predict", lambda o, j, s: [])
    jid, _ = _finished()
    assert (
        C().post(f"/jobs/{jid}/predict", {"smiles": ["CCO"] * limits.MAX_PREDICT_SMILES}).status_code == 200
    )


def test_user_smiles_never_appear_in_response_headers(monkeypatch):
    monkeypatch.setattr(runner, "run_predict", lambda o, j, s: [{"smiles": s[0]}])
    jid, _ = _finished()
    r = C().post(f"/jobs/{jid}/predict", {"smiles": ["C(C)=O"]})
    assert "C(C)=O" not in "".join(f"{k}{v}" for k, v in r.headers.items())


# ----------------------------------------------------------------------------------------------- auth and flag


def test_every_route_requires_current_user_and_fails_closed_without_a_session():
    for route in router.routes:
        calls = {d.call for d in route.dependant.dependencies}
        sub = {s.call for d in route.dependant.dependencies for s in d.dependencies}
        assert current_user in calls | sub, route.path
    app = FastAPI()
    app.include_router(router)  # no override: the real accounts dependency
    c = TestClient(app)
    jid = uuid4().hex
    for verb, path in (
        ("get", "/qsar/jobs"),
        ("post", "/qsar/jobs"),
        ("get", f"/qsar/jobs/{jid}"),
        ("delete", f"/qsar/jobs/{jid}"),
        ("get", f"/qsar/jobs/{jid}/report.md"),
        ("get", f"/qsar/jobs/{jid}/figure/fig_parity.png"),
        ("get", f"/qsar/jobs/{jid}/data"),
        ("post", f"/qsar/jobs/{jid}/predict"),
    ):
        r = getattr(c, verb)(path)
        assert r.status_code in (401, 403), (verb, path, r.status_code)


def test_mutating_routes_are_rejected_without_a_csrf_token():
    """Through the real accounts dependency: a mutating request with no CSRF token never reaches the route."""
    app = FastAPI()
    app.include_router(router)
    c = TestClient(app)
    for verb, path in (("post", "/qsar/jobs"), ("delete", f"/qsar/jobs/{uuid4().hex}")):
        assert getattr(c, verb)(path).status_code in (401, 403)
    import inspect

    from backend.accounts import deps

    assert "csrf_protect" in inspect.getsource(deps.current_user) or "authed_session" in inspect.getsource(
        deps.current_user
    )


def test_flag_off_means_404_everywhere_and_config_says_so(monkeypatch):
    from backend.main import create_app

    monkeypatch.delenv("METIS_ENABLE_QSAR", raising=False)
    c = TestClient(create_app())
    assert c.get("/config").json()["qsar"] is False
    jid = uuid4().hex
    for verb, path in (
        ("get", "/qsar/jobs"),
        ("post", "/qsar/jobs"),
        ("get", f"/qsar/jobs/{jid}"),
        ("delete", f"/qsar/jobs/{jid}"),
        ("get", f"/qsar/jobs/{jid}/report.md"),
        ("post", f"/qsar/jobs/{jid}/predict"),
    ):
        assert getattr(c, verb)(path).status_code == 404, path
    for v in ("", "0", "false", "no", "off"):
        monkeypatch.setenv("METIS_ENABLE_QSAR", v)
        assert TestClient(create_app()).get("/qsar/jobs").status_code == 404


@pytest.mark.parametrize("v", ["1", "true", "TRUE", "yes", "on"])
def test_flag_on_mounts_the_routes_and_reports_it(monkeypatch, v):
    from backend.main import create_app

    monkeypatch.setenv("METIS_ENABLE_QSAR", v)
    c = TestClient(create_app())
    assert c.get("/config").json()["qsar"] is True
    assert c.get("/qsar/jobs").status_code in (
        401,
        403,
    )  # mounted: needs a session, not the 404 of an unmounted path


# ----------------------------------------------------------------------------------------------- account deletion


def test_account_deletion_removes_the_users_jobs_and_kills_their_children():
    _, mine = _finished(A)
    _, mine2 = _finished(A)
    _, theirs = _finished(B)
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)  # noqa: S603
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)  # noqa: S603
    runner._procs[mine] = victim
    runner._procs[theirs] = other
    try:
        hooks.run_account_deleted(None, A)
        assert not mine.exists() and not mine2.exists() and theirs.exists()
        assert victim.wait(timeout=5) != 0 and other.poll() is None  # only the deleted user's child died
    finally:
        runner._procs.clear()
        victim.kill()
        other.kill()


def test_the_deletion_hook_is_registered_by_importing_the_router():
    assert router_forget in hooks._deleted


from backend.qsar.router import _forget_user as router_forget  # noqa: E402


def test_csv_text_helper_roundtrip_is_what_the_server_expects():
    # guards the helper itself: the synthetic table must hold at least MIN_STRUCTURES learnable rows
    assert len(synthetic_rows()) >= limits.MIN_STRUCTURES * 4 and "SMILES,IC50" in csv_text(synthetic_rows())
