"""How burst plugs into the app: off by default (no behaviour change), the right ops go remote, a bad setting refuses startup."""

import pytest
from burst_support import SECRET, FakeRegistry

from backend.burst import launcher as lz
from backend.burst import runtime, settings
from backend.mdprep import runner


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith("METIS_BURST_"):
            monkeypatch.delenv(k)
    lz.reset_launcher()
    runtime.reset()
    yield
    lz.reset_launcher()
    runtime.reset()


def _on(monkeypatch, mode="static"):
    monkeypatch.setenv("METIS_BURST_MODE", mode)
    monkeypatch.setenv("METIS_BURST_SECRET", SECRET.decode())
    monkeypatch.setenv("METIS_BURST_WORKER_URL", "http://127.0.0.1:9")


def test_off_by_default_runs_everything_locally(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(runner, "_run_local", lambda op, d: calls.append(("local", op)))
    for op in ("inspect", "prepare", "analyze", "viewer"):
        runner._run(op, tmp_path)
    assert calls == [("local", op) for op in ("inspect", "prepare", "analyze", "viewer")]


def test_with_burst_on_only_the_heavy_ops_go_to_the_worker(monkeypatch, tmp_path):
    _on(monkeypatch)
    local, remote = [], []
    monkeypatch.setattr(runner, "_run_local", lambda op, d: local.append(op))
    import backend.burst.remote_md as rm

    monkeypatch.setattr(
        rm, "run_remote", lambda op, d, client, launcher, timeout: remote.append((op, timeout))
    )
    for op in ("inspect", "prepare", "analyze", "viewer"):
        runner._run(op, tmp_path)
    assert local == ["inspect"]
    assert remote == [(op, runner.TIMEOUTS[op]) for op in ("prepare", "analyze", "viewer")]


def test_the_worker_never_sends_its_own_jobs_anywhere(monkeypatch):
    _on(monkeypatch)
    from backend.burst import worker_service

    assert worker_service._default_md_run() is runner._run_local


def test_the_registry_dependency_switches_to_the_remote_adapter(monkeypatch):
    from backend.burst.remote_registry import RemoteModelRegistry
    from backend.jobs import deps

    monkeypatch.setattr(deps, "_remote", None)
    monkeypatch.setattr("admet.registry.get_registry", lambda: FakeRegistry())
    assert not isinstance(deps.get_registry(), RemoteModelRegistry)  # off: the local registry
    _on(monkeypatch)
    got = deps.get_registry()
    assert isinstance(got, RemoteModelRegistry) and deps.get_registry() is got  # built once
    monkeypatch.setattr(deps, "_remote", None)


@pytest.mark.parametrize(
    ("env", "ok"),
    [
        ({}, True),  # off: nothing to check
        (
            {
                "METIS_BURST_MODE": "static",
                "METIS_BURST_SECRET": "x" * 40,
                "METIS_BURST_WORKER_URL": "http://127.0.0.1:9",
            },
            True,
        ),
        ({"METIS_BURST_MODE": "static", "METIS_BURST_WORKER_URL": "http://127.0.0.1:9"}, False),  # no secret
        (
            {
                "METIS_BURST_MODE": "static",
                "METIS_BURST_SECRET": "short",
                "METIS_BURST_WORKER_URL": "http://127.0.0.1:9",
            },
            False,
        ),
        ({"METIS_BURST_MODE": "static", "METIS_BURST_SECRET": "x" * 40}, False),  # no worker address
        (
            {
                "METIS_BURST_MODE": "static",
                "METIS_BURST_SECRET": "x" * 40,
                "METIS_BURST_WORKER_URL": "http://example.org",
            },
            False,
        ),
        ({"METIS_BURST_MODE": "bogus"}, False),
    ],
)
def test_a_bad_burst_setting_refuses_startup(monkeypatch, env, ok):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from backend.main import create_app

    if ok:
        create_app()
    else:
        with pytest.raises(settings.BurstConfigError):
            create_app()


def test_the_idle_reaper_stops_an_idle_worker_and_can_be_ended(monkeypatch):
    fake = lz.FakeLauncher(clock=lambda: 10_000.0)
    fake.running, fake._last_used = True, 0.0
    monkeypatch.setattr(lz, "_launcher", fake)
    import threading

    done = threading.Event()
    orig = fake._stop
    fake._stop = lambda: (orig(), done.set())
    monkeypatch.setenv("METIS_BURST_MODE", "static")
    stop = runtime.start_idle_reaper(interval_s=0.05)
    assert done.wait(5) and fake.stops == 1
    stop.set()


def test_the_worker_entry_point_refuses_to_run_with_burst_on_or_without_a_secret(monkeypatch, capsys):
    from backend.burst import worker_main

    monkeypatch.setenv("METIS_BURST_SECRET", SECRET.decode())
    monkeypatch.setenv("METIS_BURST_MODE", "static")
    assert worker_main.main(["--port", "1"]) == 1 and "must be off" in capsys.readouterr().err
    monkeypatch.setenv("METIS_BURST_MODE", "off")
    monkeypatch.delenv("METIS_BURST_SECRET")
    assert worker_main.main(["--port", "1"]) == 1 and "METIS_BURST_SECRET" in capsys.readouterr().err
    monkeypatch.setenv("METIS_BURST_SECRET", SECRET.decode())
    assert worker_main.build() is not None


def test_empty_numeric_settings_mean_the_default(monkeypatch):
    for k in ("IDLE_S", "BOOT_S", "MAX_UPTIME_S", "MAX_BOOTS_PER_DAY"):
        monkeypatch.setenv(f"METIS_BURST_{k}", "")
    assert settings.idle_s() == 600 and settings.boot_s() == 240 and settings.max_boots_per_day() == 12
