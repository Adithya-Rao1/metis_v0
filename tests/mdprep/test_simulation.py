import os
import time
from uuid import uuid4

import pytest

from backend.mdprep import simulation, store
from backend.mdprep.errors import MdprepError


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path / "md"))
    monkeypatch.setenv("METIS_MD_RUN", "1")
    monkeypatch.delenv("METIS_MD_MAX_RUNS", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gmx = bin_dir / "gmx"
    gmx.write_text("#!/bin/sh\n")
    gmx.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")


def _prepared(script: str, owner=None):
    jid, d = store.new_job(owner or str(uuid4()), "prepare", {})
    run = d / "run"
    run.mkdir()
    (run / "system.gro").write_text("gro")
    (run / "run.sh").write_text("#!/bin/bash\n" + script)
    (run / "run.sh").chmod(0o755)
    store.update_meta(d, state="done")
    return d


def _wait(d, want, secs=10):
    end = time.time() + secs
    while time.time() < end:
        s = simulation.status(d)
        if s["status"] in want:
            return s
        time.sleep(0.1)
    raise AssertionError(simulation.status(d))


def test_disabled_unless_the_operator_turns_it_on(monkeypatch):
    monkeypatch.delenv("METIS_MD_RUN")
    with pytest.raises(MdprepError) as e:
        simulation.start(_prepared("exit 0\n"))
    assert e.value.code == "run_disabled"


def test_needs_gromacs_and_a_prepared_system(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(MdprepError) as e:
        simulation.start(_prepared("exit 0\n"))
    assert e.value.code == "tools_missing"


def test_a_finished_run_is_read_from_run_exit():
    d = _prepared("echo hello\n")
    assert simulation.status(d)["status"] == "idle"
    simulation.start(d)
    s = _wait(d, {"finished", "failed"})
    assert s["status"] == "finished"
    assert (d / "run" / "run.log").read_text().strip() == "hello"


def test_a_failing_run_reports_failed_with_the_log_tail():
    d = _prepared("echo boom >&2\nexit 3\n")
    simulation.start(d)
    s = _wait(d, {"finished", "failed"})
    assert s["status"] == "failed" and "boom" in s["log_tail"]


def test_one_run_at_a_time_and_no_double_start():
    d1, d2 = _prepared("sleep 30\n"), _prepared("sleep 30\n")
    simulation.start(d1)
    try:
        with pytest.raises(MdprepError) as e:
            simulation.start(d1)
        assert e.value.code == "already_running"
        with pytest.raises(MdprepError) as e:
            simulation.start(d2)
        assert e.value.code == "busy"
    finally:
        simulation.stop(d1)
        _wait(d1, {"stopped", "failed"})


def test_stop_terminates_the_whole_process_group():
    d = _prepared("sleep 30 &\nwait\n")
    simulation.start(d)
    assert simulation.status(d)["status"] == "running"
    simulation.stop(d)
    s = _wait(d, {"stopped", "failed", "finished"})
    assert s["status"] == "stopped"
    assert simulation.slots_in_use() == 0


def test_stop_when_nothing_runs():
    with pytest.raises(MdprepError) as e:
        simulation.stop(_prepared("exit 0\n"))
    assert e.value.code == "not_running"


def test_progress_is_read_from_the_stage_logs():
    d = _prepared("exit 0\n")
    run = d / "run"
    for s, n in (
        ("nvt", 50000),
        ("npt1", 50000),
        ("npt2", 50000),
        ("npt3", 50000),
        ("npt4", 50000),
        ("prod", 500000),
    ):
        (run / f"{s}.mdp").write_text(f"nsteps = {n}\ndt = 0.002\n")
    (run / "em.log").write_text("x")
    (run / "nvt.log").write_text("x")
    (run / "npt1.log").write_text("           Step           Time\n          25000       50.00000\n")
    p = simulation.progress(run, None)
    assert p["stage"] == "npt1"
    assert p["total_ns"] == pytest.approx((250000 + 500000) * 0.002 / 1000)
    assert p["done_ns"] == pytest.approx((50000 * 0.002 + 50.0) / 1000)
