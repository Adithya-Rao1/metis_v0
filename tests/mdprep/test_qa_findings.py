"""Preview QA findings S2, C5, C6, C7, S7, S4, S5 for MD prep: each test asserts the observable outcome."""

import asyncio
import importlib
import os
import threading
import time
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import limits, runner, store, tools
from backend.mdprep.auth import current_user
from backend.mdprep.errors import MdprepError
from backend.schemas.interfaces import UserCtx

router = importlib.import_module("backend.mdprep.router")
USER = UserCtx(id=uuid4(), tier="free", email_verified=True)
DAY = 86400


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])


def _client(user=USER):
    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


def _prep(user=USER, state="done", age_days=0.0, **meta):
    jid, d = store.new_job(str(user.id), "prepare", {})
    (d / "run").mkdir()
    (d / "run" / "run.sh").write_text("#!/bin/bash\n")
    meta.setdefault("created", time.time() - age_days * DAY)
    store.update_meta(d, state=state, **meta)
    return jid, d


def _age(d, days):
    t = time.time() - days * DAY
    for p in [d, *d.rglob("*")]:
        os.utime(p, (t, t))


def _folders(user=USER):
    od = store.root() / str(user.id).replace("-", "")
    return sorted(p.name for p in od.iterdir()) if od.exists() else []


# ------------------------------------------------------------------ S2
def test_job_byte_cap_is_enforced_while_streaming_and_partial_data_removed(monkeypatch):
    monkeypatch.setattr(limits, "MAX_JOB_BYTES", 1000)
    jid, d = _prep()
    c = _client()
    assert c.put(f"/mdprep/jobs/{jid}/results/prod.xtc", content=b"x" * 600).status_code == 204
    r = c.put(f"/mdprep/jobs/{jid}/results/em.gro", content=b"y" * 600)
    assert r.status_code == 413 and r.json()["detail"]["code"] == "job_too_large"
    assert sorted(p.name for p in (d / "run").iterdir()) == ["prod.xtc", "run.sh"]  # no em.gro, no .part


def test_replacing_a_result_only_counts_the_new_size(monkeypatch):
    monkeypatch.setattr(limits, "MAX_JOB_BYTES", 1000)
    jid, d = _prep()
    c = _client()
    assert c.put(f"/mdprep/jobs/{jid}/results/prod.xtc", content=b"x" * 800).status_code == 204
    assert c.put(f"/mdprep/jobs/{jid}/results/prod.xtc", content=b"z" * 700).status_code == 204
    assert (d / "run" / "prod.xtc").read_bytes() == b"z" * 700


def test_user_total_cap_spans_jobs_and_is_per_user(monkeypatch):
    monkeypatch.setattr(limits, "MAX_USER_BYTES", 1000)
    j1, _ = _prep()
    j2, d2 = _prep()
    c = _client()
    assert c.put(f"/mdprep/jobs/{j1}/results/prod.xtc", content=b"x" * 600).status_code == 204
    r = c.put(f"/mdprep/jobs/{j2}/results/prod.xtc", content=b"x" * 600)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "storage_quota"
    assert not (d2 / "run" / "prod.xtc").exists()
    other = UserCtx(id=uuid4(), tier="free", email_verified=True)
    j3, _ = _prep(other)
    assert _client(other).put(f"/mdprep/jobs/{j3}/results/prod.xtc", content=b"x" * 600).status_code == 204


def test_full_storage_blocks_new_jobs(monkeypatch):
    monkeypatch.setattr(limits, "MAX_USER_BYTES", 1000)
    _, d = _prep()
    (d / "run" / "prod.xtc").write_bytes(b"x" * 1100)
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1M17"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "storage_quota"


def test_job_count_cap(monkeypatch):
    monkeypatch.setattr(limits, "MAX_JOBS_PER_USER", 3)
    for _ in range(3):
        _prep()
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1M17"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "job_limit"
    assert len(_folders()) == 3
    other = UserCtx(id=uuid4(), tier="free", email_verified=True)
    assert _client(other).post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 202


class _Req:
    def __init__(self, chunks, then=None):
        self._chunks, self._then = chunks, then

    async def stream(self):
        for c in self._chunks:
            yield c
            await asyncio.sleep(0)
        if self._then:
            raise self._then


def _run(coro):
    """asyncio.run() in its own thread: a browser (Playwright) test that ran earlier can leave an event loop running in
    the main thread, and asyncio.run() refuses to start inside a running loop. The coroutine's exception is re-raised."""
    box: dict = {}

    def target():
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - handed back to the test thread below
            box["error"] = exc

    t = threading.Thread(target=target)
    t.start()
    t.join(60)
    assert not t.is_alive(), "the coroutine did not finish"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def test_dropped_upload_leaves_no_part_file():
    jid, d = _prep()
    with pytest.raises(ConnectionError):
        _run(router.put_result(jid, "prod.xtc", _Req([b"a" * 10, b"b" * 10], ConnectionError()), USER))
    assert sorted(p.name for p in (d / "run").iterdir()) == ["run.sh"]


def test_concurrent_puts_of_one_name_do_not_interleave():
    jid, d = _prep()

    async def both():
        a = router.put_result(jid, "prod.xtc", _Req([b"A" * 1000] * 20), USER)
        b = router.put_result(jid, "prod.xtc", _Req([b"B" * 700] * 20), USER)
        await asyncio.gather(a, b)

    _run(both())
    data = (d / "run" / "prod.xtc").read_bytes()
    assert data in (b"A" * 20000, b"B" * 14000)
    assert sorted(p.name for p in (d / "run").iterdir()) == ["prod.xtc", "run.sh"]


# ------------------------------------------------------------------ C5
def test_purge_keeps_a_prep_job_that_a_running_analysis_reads():
    pj, prep = _prep(age_days=30)
    _, ana = store.new_job(str(USER.id), "analyze", {"prep_job": pj})
    store.update_meta(ana, state="running", started=time.time())
    _age(prep, 30)
    assert store.purge_old() == 0 and prep.exists()
    store.update_meta(ana, state="failed")
    assert store.purge_old() == 1 and not prep.exists()


def test_purge_keeps_a_job_with_recently_modified_files_then_purges_it_when_idle():
    _, d = _prep(age_days=30)
    (d / "run" / "prod.xtc").write_bytes(b"x")  # an upload just finished
    assert store.purge_old() == 0 and d.exists()
    _age(d, 1)
    assert store.purge_old() == 1 and not d.exists()


def test_reap_does_not_mark_a_job_stale_while_it_is_writing_files():
    _, d = _prep(state="running", started=time.time() - 10 * 3600)
    (d / "run" / "log").write_text("x")
    assert store.reap_stale() == 0 and store.read_meta(d)["state"] == "running"
    _age(d, 1)
    assert store.reap_stale() == 1 and store.read_meta(d)["state"] == "failed"


# ------------------------------------------------------------------ C6
def test_failed_rmtree_leaves_a_deleting_folder_that_the_next_purge_removes(monkeypatch):
    _, d = _prep(age_days=30)
    _age(d, 30)
    real = store.shutil.rmtree
    monkeypatch.setattr(store.shutil, "rmtree", lambda p, *a, **k: (_ for _ in ()).throw(OSError("busy")))
    assert store.purge_old() == 0
    assert not d.exists() and store.job_dir(str(USER.id), d.name) is None  # gone from the job list at once
    assert _folders() == [d.name + ".deleting"]
    assert store.count_active(str(USER.id)) == 0 and store.count_jobs(str(USER.id)) == 0
    monkeypatch.setattr(store.shutil, "rmtree", real)
    assert store.purge_old() == 1 and _folders() == []


def test_sweep_removes_old_folders_without_meta_json_but_not_recent_ones():
    od = store.root() / str(USER.id).replace("-", "")
    od.mkdir()
    old, new = od / uuid4().hex, od / uuid4().hex
    for p in (old, new):
        p.mkdir()
        (p / "x").write_text("x")
    t = time.time() - 15 * DAY
    os.utime(old, (t, t))
    assert store.purge_old() == 1
    assert not old.exists() and new.exists()


def test_deleting_folders_never_count_as_jobs():
    jid, d = _prep(state="queued")
    d.rename(d.with_name(d.name + ".deleting"))
    assert store.count_active(str(USER.id)) == 0 and store._job_dirs() == []


# ------------------------------------------------------------------ C7
def test_concurrent_meta_updates_lose_nothing_and_leave_no_temp_files():
    _, d = _prep(state="running")
    ts = [threading.Thread(target=store.update_meta, args=(d,), kwargs={f"k{i}": i}) for i in range(30)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    meta = store.read_meta(d)
    assert all(meta[f"k{i}"] == i for i in range(30))
    assert sorted(p.name for p in d.iterdir() if p.name.endswith(".tmp")) == []


def test_write_meta_uses_a_unique_temp_name(monkeypatch):
    _, d = _prep()
    seen = []
    real = os.replace
    monkeypatch.setattr(store.os, "replace", lambda a, b: (seen.append(os.path.basename(a)), real(a, b))[1])
    store.write_meta(d, {"state": "done"})
    store.write_meta(d, {"state": "done"})
    assert len(set(seen)) == 2 and "meta.json.tmp" not in seen


@pytest.mark.parametrize("state", ["running", "done"])
def test_leaving_failed_clears_error_fields(state):
    _, d = _prep(state="failed", error="stale text", error_code="stale")
    meta = store.update_meta(d, state=state)
    assert "error" not in meta and "error_code" not in meta
    assert "error_code" not in store.read_meta(d)


def test_a_failure_keeps_its_error_fields():
    _, d = _prep(state="running")
    meta = store.update_meta(d, state="failed", error_code="timeout", error="t")
    assert meta["error_code"] == "timeout"


def test_stale_clock_is_started_for_running_and_created_with_a_long_grace_for_queued():
    now = time.time()
    _, running_recent = _prep(state="running", started=now - 3600, created=now - 20 * 3600)  # long queue wait
    _, running_old = _prep(state="running", started=now - 7 * 3600)
    _, queued_waiting = _prep(state="queued", created=now - 7 * 3600)
    _, queued_lost = _prep(state="queued", created=now - 25 * 3600)
    for d in (running_recent, running_old, queued_waiting, queued_lost):
        _age(d, 1)
    assert store.reap_stale(now) == 2
    state = {
        d.name: store.read_meta(d)["state"]
        for d in (running_recent, running_old, queued_waiting, queued_lost)
    }
    assert state == {
        running_recent.name: "running",
        running_old.name: "failed",
        queued_waiting.name: "queued",
        queued_lost.name: "failed",
    }


# ------------------------------------------------------------------ S7
def test_recent_run_state_marks_a_simulation_alive_even_without_a_visible_pid():
    _, d = _prep()
    (d / "run_state.json").write_text('{"pid": 99999999, "started": 1, "stop": false}')
    assert store._simulation_alive(d) is True
    _age(d, 2)
    assert store._simulation_alive(d) is False


def test_purge_skips_a_folder_with_a_live_looking_simulation():
    _, d = _prep(age_days=30)
    (d / "run_state.json").write_text('{"pid": 99999999, "started": 1, "stop": false}')
    t = time.time() - 2 * 3600  # older than the recency window, newer than 24 h
    for p in [d, *d.rglob("*")]:
        os.utime(p, (t, t))
    assert store.purge_old() == 0 and d.exists()
    _age(d, 2)
    assert store.purge_old() == 1


# ------------------------------------------------------------------ S4
def test_rejected_requests_leave_no_job_and_use_no_quota():
    c = _client()
    for _ in range(limits.MAX_ACTIVE_PER_USER + 2):
        assert c.post("/mdprep/jobs", json={"file_b64": "not base64!!"}).status_code == 422
        assert c.post("/mdprep/jobs", json={"pdb_id": "1M17", "file_b64": "QQ=="}).status_code == 422
        assert c.post("/mdprep/inspect", json={"file_b64": "%%%"}).status_code == 422
    assert _folders() == [] and store.count_active(str(USER.id)) == 0
    assert c.post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 202


def test_submit_failure_removes_the_folder(monkeypatch):
    def boom(op, d):
        raise MdprepError("busy", "full", 503)

    monkeypatch.setattr(runner, "submit", boom)
    assert _client().post("/mdprep/jobs", json={"pdb_id": "1M17"}).status_code == 503
    assert _folders() == []


# ------------------------------------------------------------------ S5
def _sched(**kw):
    started, gates = [], {}

    def run(op, d):
        started.append(d.name)
        gates[d.name].wait(5)

    s = runner.Scheduler(run=run, **kw)
    return s, started, gates


def _job(owner, gates):
    d = store.root() / owner / uuid4().hex
    d.mkdir(parents=True, exist_ok=True)
    gates[d.name] = threading.Event()
    return d


def _wait(pred, t=3.0):
    end = time.time() + t
    while time.time() < end and not pred():
        time.sleep(0.01)
    return pred()


def test_one_user_cannot_hold_both_workers_and_others_still_run():
    s, started, gates = _sched(workers=2, per_user=1, max_queued=8)
    a, b = uuid4().hex, uuid4().hex
    a1, a2, b1 = _job(a, gates), _job(a, gates), _job(b, gates)
    s.submit("prepare", a1)
    s.submit("prepare", a2)
    s.submit("prepare", b1)
    assert _wait(lambda: set(started) == {a1.name, b1.name})
    time.sleep(0.1)
    assert a2.name not in started  # second worker went to the other user, not to a2
    gates[a1.name].set()
    assert _wait(lambda: a2.name in started)
    for g in gates.values():
        g.set()


def test_queue_cap_refuses_with_503_busy():
    s, started, gates = _sched(workers=1, per_user=1, max_queued=1)
    o = uuid4().hex
    j = [_job(o, gates) for _ in range(3)]
    s.submit("prepare", j[0])
    assert _wait(lambda: started == [j[0].name])
    s.submit("prepare", j[1])  # waits
    with pytest.raises(MdprepError) as e:
        s.submit("prepare", j[2])
    assert e.value.code == "busy" and e.value.status == 503 and not s.has_room()
    for g in gates.values():
        g.set()


def test_full_queue_is_a_503_and_leaves_no_job(monkeypatch):
    monkeypatch.setattr(runner, "has_room", lambda: False)
    r = _client().post("/mdprep/jobs", json={"pdb_id": "1M17"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "busy"
    assert _folders() == []


def test_crashed_runner_marks_the_job_failed_and_frees_the_slot():
    def run(op, d):
        raise RuntimeError("boom")

    s = runner.Scheduler(workers=1, run=run)
    _, d = _prep(state="queued")
    s.submit("prepare", d)
    assert _wait(lambda: store.read_meta(d)["state"] == "failed")
    assert s._running == 0 or _wait(lambda: s._running == 0)


def test_ligand_heavy_atom_limit():
    pytest.importorskip("rdkit")
    from backend.mdprep import ligand

    with pytest.raises(MdprepError) as e:
        ligand.prepare_ligands(None, [], "C" * (limits.MAX_LIGAND_HEAVY_ATOMS + 1), store.root(), None)
    assert e.value.code == "ligand_too_large" and e.value.status == 422
