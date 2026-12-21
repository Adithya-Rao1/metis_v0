"""Client and worker over a real loopback HTTP connection: MD prep merged back into the job folder, inference through the
registry adapter, and every failure mode ending in a fixed, user-safe state."""

import errno
import json
import os
import threading
import uuid

import pytest
from burst_support import SECRET, FakeRegistry, LiveServer, detail, fake_md_run, wait_until_empty
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from backend.burst.client import BurstClient
from backend.burst.launcher import BurstError, FakeLauncher
from backend.burst.remote_md import run_remote
from backend.burst.remote_registry import RemoteModelRegistry
from backend.burst.worker_service import create_worker_app
from backend.mdprep import store

OWNER = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def md_root(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path / "md"))


@pytest.fixture
def worker(tmp_path):
    reg = FakeRegistry()
    app = create_worker_app(SECRET, registry=reg, md_run=fake_md_run, work_root=tmp_path / "work")
    with LiveServer(app) as srv:
        srv.reg, srv.work = reg, tmp_path / "work"
        yield srv


def _job(params=None):
    jid, d = store.new_job(OWNER, "prepare", params or {"ligand": "AQ4"})
    (d / "input.pdb").write_text("ATOM")
    return jid, d


def _client(srv, secret=SECRET):
    return BurstClient(secret, lambda: srv.url)


# ---------------- MD prep ----------------
def test_merge_works_when_scratch_and_job_folder_are_on_different_filesystems(worker, monkeypatch):
    real = os.replace

    def replace(src, dst):  # a rename out of the scratch folder fails across filesystems; every other rename is untouched
        if "metis-burst-" in str(src) and not str(src).endswith(".part"):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real(src, dst)

    monkeypatch.setattr("backend.burst.remote_md.os.replace", replace)
    jid, d = _job()
    run_remote("prepare", d, _client(worker), FakeLauncher(worker.url), 60)
    assert store.read_meta(d)["state"] == "done"
    assert (d / "run" / "system.top").read_text() == "top for prepare"
    assert not list(d.rglob("*.part"))


def test_md_prep_runs_remotely_and_is_merged_back(worker):
    jid, d = _job()
    lz = FakeLauncher(worker.url)
    run_remote("prepare", d, _client(worker), lz, 60)
    meta = store.read_meta(d)
    assert (
        meta["state"] == "done"
        and meta["result"] == {"entries": ["prepare"]}
        and meta["params"] == {"ligand": "AQ4"}
    )
    assert meta["id"] == jid and meta["kind"] == "prepare" and meta["started"] > 0
    assert (d / "run" / "system.top").read_text() == "top for prepare" and (
        d / "input.pdb"
    ).read_text() == "ATOM"
    assert lz.starts == 1
    wait_until_empty(worker.work)  # the worker kept nothing (it cleans up after it has answered)
    assert not (worker.work / jid).exists()


def test_each_op_runs_the_same_way(worker):
    for op in ("inspect", "analyze", "viewer"):
        _, d = _job()
        run_remote(op, d, _client(worker), FakeLauncher(worker.url), 60)
        assert store.read_meta(d)["result"] == {"entries": [op]}


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ("launcher_fails", "compute_unavailable"),
        ("worker_down", "compute_unavailable"),
        ("wrong_secret", "compute_unavailable"),
    ],
)
def test_burst_failures_mark_the_job_failed_with_a_fixed_code(worker, setup, code):
    jid, d = _job()
    client, lz = _client(worker), FakeLauncher(worker.url)
    if setup == "launcher_fails":
        lz = FakeLauncher(worker.url, fail="boot_timeout")
    elif setup == "worker_down":
        client = BurstClient(SECRET, lambda: "http://127.0.0.1:9")
    else:
        client = _client(worker, secret=b"z" * 40)
    run_remote("prepare", d, client, lz, 60)
    meta = store.read_meta(d)
    assert meta["state"] == "failed" and meta["error_code"] == code
    assert "unavailable" in meta["error"] and "127.0.0.1" not in json.dumps(meta)
    assert not (d / "run" / "system.top").exists()


def test_a_crashing_worker_run_fails_the_job_and_the_worker_cleans_up(tmp_path):
    def boom(op, folder):
        raise RuntimeError("structure text")

    app = create_worker_app(SECRET, registry=FakeRegistry(), md_run=boom, work_root=tmp_path / "w")
    with LiveServer(app) as srv:
        jid, d = _job()
        run_remote("prepare", d, _client(srv), FakeLauncher(srv.url), 60)
        assert store.read_meta(d)["state"] == "failed"
        wait_until_empty(tmp_path / "w")


def test_a_busy_worker_gives_a_retry_later_message(tmp_path):
    gate, started = threading.Event(), threading.Event()

    def slow(op, folder):
        started.set()
        gate.wait(10)
        fake_md_run(op, folder)

    app = create_worker_app(
        SECRET, registry=FakeRegistry(), md_run=slow, work_root=tmp_path / "w", md_slots=1
    )
    with LiveServer(app) as srv:
        _, first = _job()
        t = threading.Thread(
            target=run_remote, args=("prepare", first, _client(srv), FakeLauncher(srv.url), 60)
        )
        t.start()
        assert started.wait(10)  # the only slot is now taken
        _, second = _job()
        run_remote("prepare", second, _client(srv), FakeLauncher(srv.url), 60)
        meta = store.read_meta(second)
        assert meta["state"] == "failed" and "busy" in meta["error"]
        gate.set()
        t.join(20)
        assert store.read_meta(first)["state"] == "done"


# ---------------- inference ----------------
def test_inference_goes_through_the_registry_adapter(worker):
    lz = FakeLauncher(worker.url)
    reg = RemoteModelRegistry(FakeRegistry(), _client(worker), lz)
    got = reg.predict("logd_oadmet", "CCO", 20)
    assert got.prediction.value == detail().prediction.value and got.prediction.ensemble_n == 20
    assert worker.reg.calls == [("logd_oadmet", "CCO", 20)] and lz.starts == 1
    assert reg.time_estimate_seconds("logd_oadmet", 20, 3) == 1.0  # local, no worker call
    assert len(worker.reg.calls) == 1


def test_an_untrained_endpoint_maps_to_the_registrys_own_error(worker):
    from admet.registry.registry import NotTrained

    reg = RemoteModelRegistry(FakeRegistry(), _client(worker), FakeLauncher(worker.url))
    with pytest.raises(NotTrained):
        reg.predict("missing_oadmet", "CCO", 20)


def test_inference_retries_once_on_a_dropped_connection_then_gives_up(worker, monkeypatch):
    client = _client(worker)
    real, calls = client.predict, []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise BurstError("unavailable")
        return real(*a, **k)

    monkeypatch.setattr(client, "predict", flaky)
    reg = RemoteModelRegistry(FakeRegistry(), client, FakeLauncher(worker.url))
    assert reg.predict("logd_oadmet", "CCO", 20).prediction.endpoint == "logd_oadmet" and len(calls) == 2
    monkeypatch.setattr(client, "predict", lambda *a, **k: (_ for _ in ()).throw(BurstError("unavailable")))
    with pytest.raises(BurstError):
        reg.predict("logd_oadmet", "CCO", 20)


def test_a_launcher_failure_surfaces_to_the_job(worker):
    reg = RemoteModelRegistry(FakeRegistry(), _client(worker), FakeLauncher(worker.url, fail="budget"))
    with pytest.raises(BurstError) as e:
        reg.predict("logd_oadmet", "CCO", 20)
    assert e.value.code == "budget"


# ---------------- a rogue or broken worker ----------------
def test_an_unsigned_or_altered_response_is_rejected():
    rogue = FastAPI()

    @rogue.post("/v1/predict")
    def predict():
        return JSONResponse(detail().model_dump(mode="json"))  # 200 but no signature

    with LiveServer(rogue) as srv, pytest.raises(BurstError) as e:
        _client(srv).predict("logd_oadmet", "CCO", 20)
    assert e.value.code == "bad_response"


def test_health_reports_a_live_and_a_dead_worker(worker):
    assert _client(worker).health() is True
    assert BurstClient(SECRET, lambda: "http://127.0.0.1:9").health(timeout=1) is False
