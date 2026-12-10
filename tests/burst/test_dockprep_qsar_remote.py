"""Docking prep and QSAR training/prediction on the worker, over a real loopback connection."""

import hashlib
import json
import os
import stat
import threading
import uuid

import pytest
from burst_support import SECRET, FakeRegistry, LiveServer, fake_md_run, signed, wait_until_empty
from fastapi.testclient import TestClient

from backend.burst import launcher as lz
from backend.burst import runtime
from backend.burst.client import BurstClient
from backend.burst.launcher import FakeLauncher
from backend.burst.remote_md import run_remote
from backend.burst.worker_service import create_worker_app
from backend.dockprep import sandbox
from backend.dockprep.errors import DockprepError
from backend.qsar import limits, runner, store, trust
from backend.qsar.errors import QsarError

OWNER = str(uuid.uuid4())
LINE = b'METIS_RESULT:{"ok": [{"smiles": "CCO", "value": 1.5}]}'


def fake_dock(op, payload):
    if payload.get("smiles") == "bad":
        raise DockprepError("bad_smiles", "This SMILES could not be read.", 422)
    if payload.get("smiles") == "boom":
        raise RuntimeError("structure text must not be echoed")
    return {"op": op, "echo": payload.get("smiles")}


def fake_qsar(op, folder):
    if op == "train":
        (folder / "run").mkdir(exist_ok=True)
        model = b"not really a pickle"
        (folder / "run" / "model.joblib").write_bytes(model)
        (folder / "run" / "report.json").write_text("{}")
        meta = json.loads((folder / "meta.json").read_text())
        meta.update(state="done", model_sha256=hashlib.sha256(model).hexdigest(), result={"r2": 0.5})
        (folder / "meta.json").write_text(json.dumps(meta))
        os.chmod(folder / "run" / "model.joblib", 0o666)  # noqa: S103 - a worker may carry any mode; the API must not
    else:
        smiles = json.loads((folder / "predict_in.json").read_text())["smiles"]
        assert (folder / "run" / "model.joblib").is_file() and (folder / "meta.json").is_file()
        (folder / "predict_out.json").write_bytes(
            b"METIS_RESULT:" + json.dumps({"ok": [{"smiles": s, "value": 1.5} for s in smiles]}).encode()
        )


@pytest.fixture
def worker(tmp_path):
    app = create_worker_app(
        SECRET,
        registry=FakeRegistry(),
        md_run=fake_md_run,
        qsar_run=fake_qsar,
        dock_run=fake_dock,
        work_root=tmp_path / "work",
    )
    with LiveServer(app) as srv:
        srv.work = tmp_path / "work"
        yield srv


@pytest.fixture
def burst_on(worker, monkeypatch, tmp_path):
    monkeypatch.setenv("METIS_BURST_MODE", "static")
    monkeypatch.setenv("METIS_BURST_SECRET", SECRET.decode())
    monkeypatch.setenv("METIS_BURST_WORKER_URL", worker.url)
    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "qsar"))
    lz.reset_launcher()
    runtime.reset()
    yield worker
    lz.reset_launcher()
    runtime.reset()


# ---------------- the worker routes ----------------
def test_dockprep_route_is_signed_allow_listed_and_never_echoes_a_crash():
    c = TestClient(create_worker_app(SECRET, dock_run=fake_dock, work_root=None))
    raw = json.dumps({"smiles": "CCO"}).encode()

    def post(op, body=raw, **kw):
        return c.post(
            f"/v1/dockprep/{op}",
            content=body,
            headers=kw.get("headers") or signed("POST", f"/v1/dockprep/{op}", body),
        )

    assert c.post("/v1/dockprep/ligand", content=raw).status_code == 401
    assert post("ligand").json() == {"ok": {"op": "ligand", "echo": "CCO"}}
    assert post("depict").status_code == 422  # depictions stay local
    bad = post("ligand", json.dumps({"smiles": "bad"}).encode()).json()
    assert bad["error"]["code"] == "bad_smiles"
    r = post("ligand", json.dumps({"smiles": "boom"}).encode())
    assert r.status_code == 500 and "structure" not in r.text
    assert post("ligand", b"[1]").status_code == 422
    h = signed("POST", "/v1/dockprep/ligand", b"other")
    assert c.post("/v1/dockprep/ligand", content=raw, headers=h).status_code == 400


def test_qsar_route_only_knows_train_and_predict(worker):
    c = BurstClient(SECRET, lambda: worker.url)
    import tarfile

    from burst_support import JOB

    arc = worker.work.parent / "a.tar"
    with tarfile.open(arc, "w"):
        pass
    from backend.burst.launcher import BurstError

    with pytest.raises(BurstError) as e:
        c.run_job("qsar", "inspect", JOB, arc, worker.work.parent / "o.tar", 10, 1000)
    assert e.value.code == "bad_request"


# ---------------- docking prep through the sandbox entry point ----------------
def test_run_sandboxed_goes_to_the_worker_when_burst_is_on(burst_on):
    assert sandbox.run_sandboxed("ligand", {"smiles": "CCO"}) == {"op": "ligand", "echo": "CCO"}
    with pytest.raises(DockprepError) as e:
        sandbox.run_sandboxed("ligand", {"smiles": "bad"})
    assert e.value.code == "bad_smiles" and e.value.status == 422


def test_run_sandboxed_stays_local_when_burst_is_off(monkeypatch):
    monkeypatch.delenv("METIS_BURST_MODE", raising=False)
    called = []
    monkeypatch.setattr(sandbox, "run_local", lambda op, payload, timeout=0: called.append(op) or {"ok": 1})
    assert sandbox.run_sandboxed("sites", {}) == {"ok": 1} and called == ["sites"]


def test_a_dead_worker_gives_a_clean_dockprep_error(burst_on, monkeypatch):
    monkeypatch.setenv("METIS_BURST_WORKER_URL", "http://127.0.0.1:9")
    lz.reset_launcher()
    runtime.reset()
    with pytest.raises(DockprepError) as e:
        sandbox.run_sandboxed("ligand", {"smiles": "CCO"})
    assert (
        e.value.code == "compute_unavailable" and e.value.status == 503 and "127.0.0.1" not in e.value.message
    )


# ---------------- QSAR ----------------
def _job():
    jid, d = store.new_job(OWNER, {"source": "csv", "preset": "fast"})
    (d / "data.csv").write_text("smiles,y\nCCO,1\n")
    return jid, d


def test_training_runs_on_the_worker_and_the_model_file_is_made_safe_locally(burst_on, monkeypatch):
    def no_local(*a, **k):
        raise AssertionError("the API host must not run the training child")

    monkeypatch.setattr(runner, "_spawn", no_local)
    jid, d = _job()
    runner._run(d)
    meta = store.read_meta(d)
    assert meta["state"] == "done" and meta["params"] == {"source": "csv", "preset": "fast"}
    f = d / "run" / "model.joblib"
    assert f.read_bytes() == b"not really a pickle" and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert trust.check_model_file(OWNER, jid, meta)[0] == d / "run"  # passes the API's own pre-check
    wait_until_empty(burst_on.work)  # the worker cleans up after it has answered


def test_a_prediction_ships_the_model_to_the_worker_and_never_loads_it_here(burst_on, monkeypatch):
    jid, d = _job()
    runner._run(d)

    def no_local(*a, **k):
        raise AssertionError("the API host must not run the predict child")

    monkeypatch.setattr(runner, "_spawn", no_local)
    out = runner.run_predict(OWNER, jid, ["CCO", "CCN"])
    assert [r["smiles"] for r in out] == ["CCO", "CCN"] and out[0]["value"] == 1.5
    wait_until_empty(burst_on.work)  # the worker cleans up after it has answered


def test_a_worker_prediction_error_keeps_its_fixed_code(tmp_path, monkeypatch):
    def failing(op, folder):
        if op == "predict":
            (folder / "predict_out.json").write_bytes(
                b'METIS_RESULT:{"error": {"code": "bad_input", "message": "x", "status": 422}}'
            )
        else:
            fake_qsar(op, folder)

    app = create_worker_app(SECRET, qsar_run=failing, work_root=tmp_path / "w")
    with LiveServer(app) as srv:
        for k, v in dict(
            METIS_BURST_MODE="static",
            METIS_BURST_SECRET=SECRET.decode(),
            METIS_BURST_WORKER_URL=srv.url,
            METIS_QSAR_ROOT=str(tmp_path / "q"),
        ).items():
            monkeypatch.setenv(k, v)
        lz.reset_launcher()
        runtime.reset()
        jid, d = _job()
        runner._run(d)
        with pytest.raises(QsarError) as e:
            runner.run_predict(OWNER, jid, ["CCO"])
        assert e.value.code == "bad_input" and e.value.status == 422
    lz.reset_launcher()
    runtime.reset()


def test_a_job_deleted_while_it_trains_is_not_brought_back(tmp_path, monkeypatch):
    gate, started = threading.Event(), threading.Event()

    def slow(op, folder):
        started.set()
        gate.wait(10)
        fake_qsar(op, folder)

    app = create_worker_app(SECRET, qsar_run=slow, work_root=tmp_path / "w")
    with LiveServer(app) as srv:
        monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "q"))
        jid, d = _job()
        client = BurstClient(SECRET, lambda: srv.url)
        t = threading.Thread(
            target=run_remote,
            args=("train", d, client, FakeLauncher(srv.url), limits.TIMEOUTS_S["fast"]),
            kwargs=dict(kind="qsar", store=store, max_bytes=limits.MAX_JOB_BYTES),
        )
        t.start()
        assert started.wait(10)
        store.remove_job(d)
        gate.set()
        t.join(20)
        assert not d.exists()


def test_a_busy_or_dead_worker_fails_a_qsar_job_cleanly(burst_on, monkeypatch):
    monkeypatch.setenv("METIS_BURST_WORKER_URL", "http://127.0.0.1:9")
    lz.reset_launcher()
    runtime.reset()
    jid, d = _job()
    runner._run(d)
    meta = store.read_meta(d)
    assert meta["state"] == "failed" and meta["error_code"] == "compute_unavailable"


def test_deleting_a_running_remote_job_stops_the_workers_copy(tmp_path, monkeypatch):
    """The delete reaches the worker, which kills the running child and removes the folder; nothing comes back."""
    import subprocess
    import sys
    import time

    procs, started = [], threading.Event()

    def long_running(op, folder):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)  # noqa: S603
        procs.append(p)
        with runner._procs_lock:
            runner._procs[folder] = p  # how the real training child is registered
        started.set()
        p.wait()

    app = create_worker_app(SECRET, qsar_run=long_running, work_root=tmp_path / "w")  # real cancel hook
    with LiveServer(app) as srv:
        for k, v in dict(
            METIS_BURST_MODE="static",
            METIS_BURST_SECRET=SECRET.decode(),
            METIS_BURST_WORKER_URL=srv.url,
            METIS_QSAR_ROOT=str(tmp_path / "q"),
        ).items():
            monkeypatch.setenv(k, v)
        lz.reset_launcher()
        runtime.reset()
        jid, d = _job()
        t = threading.Thread(target=runner._run, args=(d,))
        t.start()
        assert started.wait(15)
        runner.cancel(d)  # what DELETE /qsar/jobs/{id} does, then the folder goes
        store.remove_job(d)
        deadline = time.time() + 15
        while procs[0].poll() is None and time.time() < deadline:
            time.sleep(0.1)
        assert procs[0].poll() is not None, "the worker's training child is still running"
        t.join(20)
        assert not t.is_alive() and not d.exists()
        wait_until_empty(tmp_path / "w")
    lz.reset_launcher()
    runtime.reset()
    procs[0].kill()


def test_account_deletion_stops_the_workers_running_jobs(burst_on, monkeypatch):
    purged = []
    monkeypatch.setattr(BurstClient, "purge", lambda self, jid, timeout=15.0: purged.append(jid))
    jid, d = _job()
    store.update_meta(d, state="running")
    done_jid, done = _job()
    store.update_meta(done, state="done")
    runner.cancel_owner(OWNER)
    import time

    for _ in range(50):
        if purged:
            break
        time.sleep(0.1)
    assert purged == [jid]  # only the unfinished job


def test_cancel_does_nothing_remote_when_burst_is_off(monkeypatch, tmp_path):
    monkeypatch.delenv("METIS_BURST_MODE", raising=False)
    monkeypatch.setattr(BurstClient, "purge", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no")))
    runner.cancel(tmp_path)
