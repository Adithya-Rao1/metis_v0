"""The maintenance runner records every run for the monitor, and the monitor alerts on a failed or stale run."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

from backend.maintenance import runner

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("metis_healthcheck", ROOT / "deploy/ops/healthcheck.py")
hc = importlib.util.module_from_spec(_spec)
sys.modules["metis_healthcheck"] = hc
_spec.loader.exec_module(hc)


@pytest.fixture
def md_root(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    return tmp_path


def _status(root):
    return json.loads((root / runner.STATUS_NAME).read_text())


def test_a_successful_run_is_recorded(md_root):
    runner._record_status(True, {"mdprep_jobs": 2}, [])
    s = _status(md_root)
    assert s["ok"] is True and s["failed_steps"] == [] and s["counts"] == {"mdprep_jobs": 2}
    assert hc.check_maintenance(md_root, 3).level == "ok"


def test_a_failed_run_is_recorded_with_step_names_only(md_root):
    runner._record_status(False, {}, ["unverified_accounts"])
    r = hc.check_maintenance(md_root, 3)
    assert r.level == "crit" and "unverified_accounts" in r.detail


def test_nothing_is_written_without_an_md_root(tmp_path, monkeypatch):
    monkeypatch.delenv("METIS_MD_ROOT", raising=False)
    runner._record_status(True, {}, [])  # must not raise or write anywhere


def test_an_unwritable_root_does_not_fail_the_run(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("METIS_MD_ROOT", str(blocker / "sub"))
    runner._record_status(True, {}, [])


def test_the_monitor_warns_when_never_run_and_alerts_when_stale_or_unreadable(md_root):
    assert hc.check_maintenance(md_root, 3).level == "warn"
    runner._record_status(True, {}, [])
    assert hc.check_maintenance(md_root, 3, now=time.time() + 4 * 3600).level == "crit"
    (md_root / runner.STATUS_NAME).write_text("not json")
    assert hc.check_maintenance(md_root, 3).level == "crit"


def test_the_status_file_is_ignored_by_the_purge(md_root):
    from backend.mdprep import store

    runner._record_status(True, {}, [])
    assert store.purge_old() == 0 and (md_root / runner.STATUS_NAME).exists()
