"""Job folders: per-owner layout, caps, stale reaping, retention purge, owner deletion, the maintenance runner step."""

from __future__ import annotations

import logging
import os
import time
from uuid import uuid4

import pytest

from backend.maintenance import runner as maint
from backend.qsar import limits, runner, store

DAY = 86400


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "qsar"
    r.mkdir()
    monkeypatch.setenv("METIS_QSAR_ROOT", str(r))
    return r


def _job(owner, state="done", age_days=0.0, started=None, **extra):
    _, d = store.new_job(owner, {"source": "csv", "preset": "fast"})
    fields = {"state": state, "created": time.time() - age_days * DAY, **extra}
    if started is not None:
        fields["started"] = started
    store.update_meta(d, **fields)
    return d


def _age(d, days):
    t = time.time() - days * DAY
    for p in [d, *d.rglob("*")]:
        os.utime(p, (t, t))


def test_folders_are_per_owner_and_ids_are_random_hex(root):
    a, b = str(uuid4()), str(uuid4())
    d = _job(a)
    assert d.parent == root / a.replace("-", "") and len(d.name) == 32
    assert store.job_dir(a, d.name) == d
    assert store.job_dir(b, d.name) is None  # another owner: not found
    for bad in ("../" + d.name, d.name.upper(), d.name[:-1], "", "x" * 32, d.name + "/.."):
        assert store.job_dir(a, bad) is None
    assert (d.stat().st_mode & 0o777) == 0o700


def test_counts_and_user_bytes(root):
    o = str(uuid4())
    _job(o, "queued")
    d = _job(o, "running")
    _job(o, "done")
    (d / "x.bin").write_bytes(b"x" * 1000)
    (d / "link").symlink_to(d / "x.bin")
    assert store.count_active(o) == 2 and store.count_jobs(o) == 3
    assert 1000 <= store.user_bytes(o) < 5000  # the symlink is not counted twice
    assert store.count_active(str(uuid4())) == 0


def test_a_non_uuid_owner_is_refused(root):
    for fn in (store.delete_owner, store.count_jobs):
        with pytest.raises(ValueError):
            fn("../../etc")


def test_purge_removes_only_old_finished_jobs(root):
    o = str(uuid4())
    old_done = _job(o, "done", 30)
    old_failed = _job(o, "failed", 30)
    fresh = _job(o, "done", 1)
    for d in (old_done, old_failed):
        _age(d, 30)
    assert store.purge_old() == 2
    assert not old_done.exists() and not old_failed.exists() and fresh.exists()


def test_a_folder_with_recent_activity_is_not_purged(root):
    d = _job(str(uuid4()), "done", 30)
    (d / "run").mkdir()
    (d / "run" / "model.joblib").write_bytes(b"x")  # modified just now: in use
    assert store.purge_old() == 0 and d.exists()


def test_stale_running_and_queued_jobs_are_reaped_then_expire(root):
    o = str(uuid4())
    now = time.time()
    running = _job(o, "running", 1, started=now - limits.STALE_AFTER_S - 100)
    queued = _job(o, "queued", 1 / 24)  # one hour in the queue: legitimate
    queued_old = _job(o, "queued", 1)
    store.update_meta(queued_old, created=now - limits.STALE_QUEUED_S - 100)
    young = _job(o, "running", 0, started=now - 60)
    for d in (running, queued, queued_old, young):
        _age(d, 1)
    assert store.reap_stale(now) == 2  # `running` (past STALE_AFTER_S) and `queued_old` (past STALE_QUEUED_S)
    assert store.read_meta(running)["error_code"] == "stale" and store.read_meta(running)["state"] == "failed"
    assert store.read_meta(queued_old)["state"] == "failed"
    assert store.read_meta(queued)["state"] == "queued" and store.read_meta(young)["state"] == "running"
    # a reaped job then expires like any failed job once the retention period has passed
    assert store.purge_old(now + 15 * DAY) >= 2
    assert not running.exists() and not queued_old.exists()


def test_a_running_job_that_is_still_writing_is_not_reaped(root):
    d = _job(str(uuid4()), "running", 1, started=time.time() - limits.STALE_AFTER_S - 100)
    (d / "run").mkdir()
    (d / "run" / "progress").write_text("x")  # fresh content: the worker is alive
    assert store.reap_stale() == 0 and store.read_meta(d)["state"] == "running"


def test_later_state_clears_an_old_error(root):
    d = _job(str(uuid4()), "failed", error_code="stale", error="x")
    store.update_meta(d, state="done")
    assert "error_code" not in store.read_meta(d)


def test_leftovers_are_swept(root):
    o = str(uuid4()).replace("-", "")
    (root / o).mkdir()
    gone = root / o / (uuid4().hex + ".deleting")
    gone.mkdir()
    (gone / "f").write_text("x")
    orphan = root / o / uuid4().hex
    orphan.mkdir()
    _age(orphan, 30)
    assert store.purge_old() == 2 and not gone.exists() and not orphan.exists()


def test_symlinks_in_the_tree_are_never_followed(root, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("keep")
    owner = uuid4()
    (root / owner.hex).symlink_to(victim, target_is_directory=True)
    assert store.delete_owner(str(owner)) == 0 and store.purge_old(time.time() + 99 * DAY) == 0
    assert (victim / "keep").exists()
    # a symlinked job folder inside a real owner folder is skipped as well
    o2 = str(uuid4())
    _job(o2)
    (root / o2.replace("-", "") / uuid4().hex).symlink_to(victim, target_is_directory=True)
    assert store.count_jobs(o2) == 1
    store.purge_old(time.time() + 99 * DAY)
    assert (victim / "keep").exists()


def test_delete_owner_removes_all_of_that_users_jobs_only(root):
    me, other = str(uuid4()), str(uuid4())
    mine = [_job(me), _job(me, "running"), _job(me, "queued")]
    theirs = _job(other)
    assert store.delete_owner(me) == 3
    assert not any(d.exists() for d in mine) and not (root / me.replace("-", "")).exists() and theirs.exists()
    assert store.delete_owner(str(uuid4())) == 0


def test_a_missing_root_is_zero_and_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "nope"))
    assert (
        store.purge_old() == 0 and store.delete_owner(str(uuid4())) == 0 and not (tmp_path / "nope").exists()
    )


def test_garbage_in_the_root_is_ignored(root):
    bad = root / uuid4().hex / uuid4().hex
    bad.mkdir(parents=True)
    (bad / "meta.json").write_text("{not json")
    (root / "stray-file").write_text("x")
    assert store.purge_old() == 0 and bad.exists()


def test_the_maintenance_runner_purges_qsar_jobs_and_logs_counts_only(root, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path / "md"))
    d = _job(str(uuid4()), "failed", 30)
    _age(d, 30)
    stale = _job(str(uuid4()), "running", 1, started=time.time() - limits.STALE_AFTER_S - 10)
    _age(stale, 1)
    monkeypatch.setattr(maint, "_STEPS", ())
    caplog.set_level(logging.INFO, logger="metis.maintenance")
    counts = maint.run_once(None)
    assert counts == {"mdprep_jobs": 0, "qsar_jobs": 1} and not d.exists()
    assert store.read_meta(stale)["state"] == "failed"  # the same run reaped it (it expires 14 days later)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "qsar_jobs=1" in text and str(root) not in text and d.name not in text


def test_a_failing_qsar_step_does_not_hide_the_others(monkeypatch, caplog):
    def boom():
        raise OSError("/secret/path")

    monkeypatch.setattr(maint, "_STEPS", ())
    monkeypatch.setattr(maint, "_purge_qsar", boom)
    monkeypatch.setattr(maint, "_purge_mdprep", lambda: 5)
    caplog.set_level(logging.INFO, logger="metis.maintenance")
    with pytest.raises(RuntimeError, match="qsar_jobs"):
        maint.run_once(None)
    assert "secret" not in "\n".join(r.getMessage() for r in caplog.records)


def test_scheduler_is_bounded_and_fair(root, monkeypatch):
    import threading

    gate = threading.Event()
    started: list[str] = []

    def slow(d):
        started.append(d.parent.name)
        gate.wait(5)

    s = runner.Scheduler(workers=2, per_user=1, max_queued=3, run=slow)
    a, b = str(uuid4()), str(uuid4())
    a1, a2, b1 = _job(a, "queued"), _job(a, "queued"), _job(b, "queued")
    s.submit(a1)
    s.submit(a2)  # same owner: waits although a worker is free
    s.submit(b1)
    time.sleep(0.3)
    assert sorted(started) == sorted([a.replace("-", ""), b.replace("-", "")])  # one per user
    s.submit(_job(b, "queued"))
    s.submit(_job(a, "queued"))
    with pytest.raises(Exception) as e:
        s.submit(_job(a, "queued"))  # waiting room (3) is full
    assert getattr(e.value, "code", "") == "busy"
    gate.set()
    time.sleep(0.5)
    assert len(started) == 5  # all five admitted jobs ran; the sixth was refused


def test_a_crashed_runner_fails_the_job_instead_of_leaving_it_queued(root):
    def boom(d):
        raise RuntimeError("secret user smiles CCO")

    s = runner.Scheduler(workers=1, run=boom)
    d = _job(str(uuid4()), "queued")
    s.submit(d)
    for _ in range(50):
        if store.read_meta(d)["state"] != "queued":
            break
        time.sleep(0.05)
    m = store.read_meta(d)
    assert m["state"] == "failed" and m["error_code"] == "job_failed" and "secret" not in str(m)
