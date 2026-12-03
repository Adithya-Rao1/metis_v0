"""Account deletion removes the user's MD prep job folders (store.delete_owner, registered as an account hook)."""

from __future__ import annotations

import time
import uuid

import pytest

from backend.accounts import hooks
from backend.mdprep import router as _router  # noqa: F401 - importing the router registers the deletion hook
from backend.mdprep import simulation, store


@pytest.fixture
def md_root(tmp_path, monkeypatch):
    root = tmp_path / "md"
    root.mkdir()
    monkeypatch.setenv("METIS_MD_ROOT", str(root))
    return root


def _job(owner, state="done"):
    _, d = store.new_job(owner, "prepare", {})
    store.update_meta(d, state=state, created=time.time())
    (d / "big.bin").write_bytes(b"x" * 10)
    return d


def test_delete_owner_removes_every_job_of_that_user_only(md_root):
    me, other = str(uuid.uuid4()), str(uuid.uuid4())
    mine = [_job(me), _job(me, "running"), _job(me, "queued")]
    theirs = _job(other)
    assert store.delete_owner(me) == 3
    assert not any(d.exists() for d in mine) and not (md_root / me.replace("-", "")).exists()
    assert theirs.exists()


def test_a_missing_owner_or_root_is_zero_and_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path / "nope"))
    assert store.delete_owner(str(uuid.uuid4())) == 0
    assert not (tmp_path / "nope").exists()


def test_a_non_uuid_owner_is_refused(md_root):
    with pytest.raises(ValueError):
        store.delete_owner("../../etc")


def test_a_symlinked_owner_folder_is_not_followed(md_root, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    owner = str(uuid.uuid4())
    (md_root / owner.replace("-", "")).symlink_to(victim, target_is_directory=True)
    assert store.delete_owner(owner) == 0
    assert (victim / "keep.txt").exists()


def test_a_running_simulation_is_stopped_first(md_root, monkeypatch):
    owner = str(uuid.uuid4())
    d = _job(owner)
    stopped = []
    monkeypatch.setattr(simulation, "_running", lambda path: path == d)
    monkeypatch.setattr(simulation, "stop", lambda path: stopped.append(path))
    assert store.delete_owner(owner) == 1
    assert stopped == [d] and not d.exists()


def test_the_account_deleted_hook_removes_the_folders(md_root):
    owner = uuid.uuid4()
    d = _job(str(owner))
    hooks.run_account_deleted(None, owner)
    assert not d.exists()
