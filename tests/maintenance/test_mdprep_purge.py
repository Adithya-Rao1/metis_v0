"""The MD prep retention purge (store.purge_old) as run by the maintenance runner. No database needed."""

from __future__ import annotations

import logging
import os
import time
from uuid import uuid4

import pytest

from backend.maintenance import runner
from backend.mdprep import store

DAY = 86400


@pytest.fixture
def md_root(tmp_path, monkeypatch):
    root = tmp_path / "md"
    root.mkdir()
    monkeypatch.setenv("METIS_MD_ROOT", str(root))
    return root


def _job(owner, state, age_days):
    _, d = store.new_job(owner, "prepare", {})
    store.update_meta(d, state=state, created=time.time() - age_days * DAY)
    return d


def test_old_finished_job_is_removed(md_root):
    d = _job(str(uuid4()), "done", 30)
    (d / "big.bin").write_bytes(b"x" * 10)
    os.utime(
        d / "big.bin", (time.time() - 30 * DAY,) * 2
    )  # old content: not in use (a fresh file would protect it)
    assert store.purge_old() == 1
    assert not d.exists()


def test_fresh_finished_and_recent_unfinished_jobs_are_kept(md_root):
    o = str(uuid4())
    fresh = _job(o, "done", 1)
    running = _job(o, "running", 1 / 24)  # one hour old: still within every timeout
    queued = _job(o, "queued", 1 / 24)
    assert store.purge_old() == 0
    assert fresh.exists() and running.exists() and queued.exists()
    assert store.read_meta(running)["state"] == "running"


def test_stale_unfinished_job_is_marked_failed_then_expires(md_root):
    o = str(uuid4())
    stale = _job(o, "running", 1)  # a day old: its worker is long gone
    ancient = _job(o, "queued", 60)
    assert store.reap_stale() == 2
    meta = store.read_meta(stale)
    assert meta["state"] == "failed" and meta["error_code"] == "stale"
    assert store.purge_old() == 1  # only the one past the 14 day retention is removed
    assert stale.exists() and not ancient.exists()


def test_old_job_with_a_live_simulation_is_kept(md_root, monkeypatch):
    from backend.mdprep import simulation

    d = _job(str(uuid4()), "done", 30)
    monkeypatch.setattr(simulation, "_running", lambda path: path == d)
    assert store.purge_old() == 0 and d.exists()
    monkeypatch.setattr(simulation, "_running", lambda path: False)
    assert store.purge_old() == 1 and not d.exists()


def test_missing_root_is_ok_and_is_not_created(tmp_path, monkeypatch):
    gone = tmp_path / "nope"
    monkeypatch.setenv("METIS_MD_ROOT", str(gone))
    assert store.purge_old() == 0
    assert not gone.exists()


def test_symlinks_are_not_followed(md_root, tmp_path):
    outside = tmp_path / "outside"
    victim = outside / uuid4().hex
    victim.mkdir(parents=True)
    store.write_meta(victim, {"state": "done", "created": time.time() - 99 * DAY})
    # an owner-level symlink pointing at a directory of old finished jobs outside the root
    os.symlink(outside, md_root / uuid4().hex)
    # a job-level symlink inside a real owner dir
    owner = uuid4().hex
    (md_root / owner).mkdir()
    os.symlink(victim, md_root / owner / uuid4().hex)
    assert store.purge_old() == 0
    assert (victim / "meta.json").is_file()


def test_garbage_in_the_root_is_ignored(md_root):
    owner = uuid4().hex
    bad = md_root / owner / uuid4().hex
    bad.mkdir(parents=True)
    (bad / "meta.json").write_text("{not json")
    (md_root / "stray-file").write_text("x")
    (md_root / "not-an-owner").mkdir()
    assert store.purge_old() == 0
    assert bad.exists()


def test_runner_invokes_the_purge(md_root, monkeypatch):
    d = _job(str(uuid4()), "failed", 30)
    calls = []
    real = store.purge_old
    monkeypatch.setattr(store, "purge_old", lambda: calls.append(1) or real())
    monkeypatch.setattr(runner, "_STEPS", ())
    counts = runner.run_once(None)  # no database steps, so no factory is touched
    assert calls == [1] and counts == {"mdprep_jobs": 1, "qsar_jobs": 0} and not d.exists()


def test_purge_failure_does_not_stop_the_other_steps(monkeypatch, caplog):
    ran = []

    class _S:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **k):
            ran.append(1)
            return type("R", (), {"scalar_one": lambda self: 0})()

    monkeypatch.setattr(runner, "request_session", lambda f, u: _S())

    def boom():
        raise OSError("/secret/path")

    monkeypatch.setattr(runner, "_purge_mdprep", boom)
    caplog.set_level(logging.INFO, logger="metis.maintenance")
    with pytest.raises(RuntimeError, match="mdprep_jobs"):
        runner.run_once(None)
    assert len(ran) == len(runner._STEPS)
    assert "secret" not in "\n".join(r.getMessage() for r in caplog.records)
