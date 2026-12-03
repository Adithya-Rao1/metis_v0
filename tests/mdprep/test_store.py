import time
from uuid import uuid4

import pytest

from backend.mdprep import store


@pytest.fixture(autouse=True)
def md_root(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))


def test_job_is_visible_only_to_its_owner():
    a, b = str(uuid4()), str(uuid4())
    jid, d = store.new_job(a, "prepare", {"pdb_id": "1M17"})
    assert store.job_dir(a, jid) == d
    assert store.job_dir(b, jid) is None


@pytest.mark.parametrize("jid", ["", "../x", "A" * 32, "0" * 31, "0" * 33, "g" * 32, None])
def test_job_id_must_be_32_hex(jid):
    assert store.job_dir(str(uuid4()), jid) is None


def test_owner_must_be_a_uuid():
    with pytest.raises(ValueError):
        store.new_job("../../etc", "prepare", {})


def test_meta_roundtrip_and_update():
    jid, d = store.new_job(str(uuid4()), "prepare", {"ph": 7.0})
    assert store.read_meta(d)["state"] == "queued"
    store.update_meta(d, state="done", result={"x": 1})
    meta = store.read_meta(d)
    assert meta["state"] == "done" and meta["result"] == {"x": 1} and meta["params"] == {"ph": 7.0}


def test_count_active_counts_queued_and_running_only():
    o = str(uuid4())
    _, d1 = store.new_job(o, "prepare", {})
    _, d2 = store.new_job(o, "prepare", {})
    _, d3 = store.new_job(o, "prepare", {})
    store.update_meta(d2, state="running")
    store.update_meta(d3, state="done")
    assert store.count_active(o) == 2
    assert store.count_active(str(uuid4())) == 0


def test_purge_removes_old_finished_jobs_and_old_abandoned_ones_only():
    o = str(uuid4())
    _, old_done = store.new_job(o, "prepare", {})
    _, old_running = store.new_job(o, "prepare", {})
    _, recent_running = store.new_job(o, "prepare", {})
    _, new_done = store.new_job(o, "prepare", {})
    store.update_meta(old_done, state="done", created=time.time() - 30 * 86400)
    store.update_meta(
        old_running, state="running", created=time.time() - 30 * 86400
    )  # its worker is long gone
    store.update_meta(recent_running, state="running")
    store.update_meta(new_done, state="done")
    assert store.purge_old() == 2
    assert not old_done.exists() and not old_running.exists()
    assert recent_running.exists() and new_done.exists()
