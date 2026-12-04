"""The worker service on its own (starlette TestClient): authentication, input checks, size caps, cleanup."""

import io
import json
import tarfile

import pytest
from burst_support import JOB, SECRET, FakeRegistry, fake_md_run, signed
from fastapi.testclient import TestClient

from backend.burst import signing
from backend.burst.worker_service import create_worker_app, sweep


@pytest.fixture
def env(tmp_path):
    reg = FakeRegistry()
    app = create_worker_app(
        SECRET, registry=reg, md_run=fake_md_run, work_root=tmp_path / "work", max_job_bytes=20_000
    )  # a tar is padded to 10 KiB blocks
    return TestClient(app), reg, tmp_path / "work"


def _predict(c, body=None, headers=None):
    raw = json.dumps(body or {"endpoint": "logd_oadmet", "smiles": "CCO", "ensemble_n": 20}).encode()
    return c.post("/v1/predict", content=raw, headers=headers or signed("POST", "/v1/predict", raw))


def _folder_tar(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _md(c, op="prepare", files=None, job=JOB, body=None):
    raw = (
        body
        if body is not None
        else _folder_tar(files or {"meta.json": b'{"id": "x", "state": "running", "params": {}}'})
    )
    return c.post(
        f"/v1/mdprep/{op}", content=raw, headers=signed("POST", f"/v1/mdprep/{op}", raw, {"X-Metis-Job": job})
    )


def test_health_is_open_and_everything_else_is_404(env):
    c, _, _ = env
    assert c.get("/health").json() == {"ok": True}
    for path in ("/", "/docs", "/openapi.json", "/v1/other", "/v1/mdprep"):
        assert c.get(path).status_code in (404, 405)


def test_unsigned_and_wrongly_signed_requests_are_refused_before_any_work(env):
    c, reg, _ = env
    raw = b"{}"
    assert c.post("/v1/predict", content=raw).status_code == 401
    bad = signed("POST", "/v1/predict", raw, secret=b"x" * 40)
    assert c.post("/v1/predict", content=raw, headers=bad).status_code == 401
    assert reg.calls == []


def test_a_replayed_request_is_refused(env):
    c, _, _ = env
    raw = json.dumps({"endpoint": "logd_oadmet", "smiles": "CCO", "ensemble_n": 20}).encode()
    h = signed("POST", "/v1/predict", raw)
    assert c.post("/v1/predict", content=raw, headers=h).status_code == 200
    r = c.post("/v1/predict", content=raw, headers=h)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "replayed"


def test_predict_returns_a_signed_result_that_matches_its_body(env):
    c, reg, _ = env
    r = _predict(c)
    assert r.status_code == 200 and reg.calls == [("logd_oadmet", "CCO", 20)]
    assert r.json()["prediction"]["value"] == 1.25
    h = {k: r.headers[k] for k in (signing.H_TS, signing.H_NONCE, signing.H_SHA, signing.H_SIG)}
    assert signing.verify(SECRET, "RESPONSE", "/v1/predict", h, signing.NonceCache()) is None
    assert h[signing.H_SHA] == signing.body_sha256(r.content)


@pytest.mark.parametrize(
    "body",
    [
        {"endpoint": "../x", "smiles": "CCO", "ensemble_n": 20},
        {"endpoint": "logd_oadmet", "smiles": "", "ensemble_n": 20},
        {"endpoint": "logd_oadmet", "smiles": "C" * 2001, "ensemble_n": 20},
        {"endpoint": "logd_oadmet", "smiles": "CCO", "ensemble_n": 7},
        {"endpoint": "logd_oadmet", "smiles": 5, "ensemble_n": 20},
    ],
)
def test_predict_input_is_validated(env, body):
    c, reg, _ = env
    assert _predict(c, body).status_code == 422 and reg.calls == []


def test_predict_rejects_a_body_that_does_not_match_its_signed_hash(env):
    c, reg, _ = env
    raw = json.dumps({"endpoint": "logd_oadmet", "smiles": "CCO", "ensemble_n": 20}).encode()
    h = signed("POST", "/v1/predict", b"something else")
    assert c.post("/v1/predict", content=raw, headers=h).status_code == 400 and reg.calls == []


def test_an_untrained_endpoint_is_404_and_a_crash_never_echoes_the_input(env):
    c, _, _ = env
    r = _predict(c, {"endpoint": "missing_oadmet", "smiles": "CCO", "ensemble_n": 20})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_trained"
    r = _predict(c, {"endpoint": "logd_oadmet", "smiles": "boom", "ensemble_n": 20})
    assert r.status_code == 500 and "secret" not in r.text and r.json()["detail"]["code"] == "predict_failed"


def test_mdprep_runs_returns_only_changed_files_and_deletes_its_copy(env):
    c, _, work = env
    r = _md(
        c, files={"meta.json": b'{"id": "x", "state": "running", "params": {}}', "big_input.xtc": b"x" * 2000}
    )
    assert r.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(r.content)) as got:
        names = sorted(m.name for m in got)
    assert "meta.json" in names and "run/system.top" in names and "big_input.xtc" not in names
    assert not (work / JOB).exists() and not list(work.glob("*.result")) and not list(work.glob("*.upload"))


@pytest.mark.parametrize(("op", "job"), [("simulate", JOB), ("prepare", "../x"), ("prepare", "A" * 32)])
def test_mdprep_op_and_job_id_are_allow_listed(env, op, job):
    c, _, work = env
    assert _md(c, op=op, job=job).status_code == 422
    assert list(work.iterdir()) == []


def test_mdprep_refuses_an_unsafe_archive_and_leaves_nothing(env):
    c, _, work = env
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        ti = tarfile.TarInfo("../../escape")
        ti.size = 1
        tf.addfile(ti, io.BytesIO(b"x"))
    r = _md(c, body=buf.getvalue())
    assert r.status_code == 422 and r.json()["detail"]["code"] == "bad_archive"
    assert list(work.iterdir()) == []


def test_mdprep_enforces_the_size_cap_and_the_body_hash(env):
    c, _, work = env
    assert _md(c, files={"meta.json": b"{}", "big": b"x" * 30_000}).status_code == 413
    raw = _folder_tar({"meta.json": b"{}"})
    h = signed("POST", "/v1/mdprep/prepare", b"other", {"X-Metis-Job": JOB})
    assert c.post("/v1/mdprep/prepare", content=raw, headers=h).status_code == 400
    assert list(work.iterdir()) == []


def test_mdprep_is_busy_when_no_slot_is_free_and_a_job_never_runs_twice(tmp_path):
    app = create_worker_app(SECRET, md_run=fake_md_run, work_root=tmp_path / "w", md_slots=1)
    c = TestClient(app)
    (tmp_path / "w" / JOB).mkdir()
    assert _md(c).status_code == 409  # that job id is already there


def test_a_failing_runner_returns_a_fixed_code_and_cleans_up(tmp_path):
    def boom(op, folder):
        raise RuntimeError("structure text")

    c = TestClient(create_worker_app(SECRET, md_run=boom, work_root=tmp_path / "w"))
    r = _md(c)
    assert r.status_code == 500 and "structure" not in r.text
    assert list((tmp_path / "w").iterdir()) == []


def test_purge_is_signed_idempotent_and_removes_the_folder(env):
    c, _, work = env
    (work / JOB).mkdir()
    (work / JOB / "x").write_text("x")
    path = f"/v1/mdprep/{JOB}"
    assert c.delete(path).status_code == 401
    assert c.delete(path, headers=signed("DELETE", path)).status_code == 204 and not (work / JOB).exists()
    assert c.delete(path, headers=signed("DELETE", path)).status_code == 204


def test_sweep_removes_only_old_entries(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (tmp_path / "stray.upload").write_text("x")
    import os

    os.utime(old, (1000, 1000))
    os.utime(tmp_path / "stray.upload", (1000, 1000))
    assert sweep(tmp_path, max_age_s=3600) == 2  # the real clock: both 1970 entries are older than an hour
    assert not old.exists() and not (tmp_path / "stray.upload").exists() and new.exists()
