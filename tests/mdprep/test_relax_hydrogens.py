import subprocess

from backend.mdprep import build
from backend.mdprep.changelog import ChangeLog


def _fake_run(ok, out_text="   1   -1.0E+04\n 500   -2.0E+04\n"):
    def run(cmd, cwd, **kw):
        if ok:
            (cwd / "sys_relaxed.rst7").write_text("relaxed")
            (cwd / "relax_h.out").write_text(out_text)
        return subprocess.CompletedProcess(cmd, 0 if ok else 1, "", "")

    return run


def test_relaxation_replaces_coordinates_and_keeps_the_original(tmp_path, monkeypatch):
    (tmp_path / "sys.inpcrd").write_text("built")
    monkeypatch.setattr(build.subprocess, "run", _fake_run(True))
    log = ChangeLog()
    assert build.relax_hydrogens(tmp_path, log, steps=500) is True
    assert (tmp_path / "sys.inpcrd").read_text() == "relaxed" and (tmp_path / "sys_prerelax.inpcrd").read_text() == "built"
    entry = log.entries[-1]
    assert entry.title == "Hydrogen relaxation" and "-10000 to -20000" in dict(entry.items)["Potential energy (kcal/mol)"]


def test_a_failed_relaxation_keeps_the_built_coordinates_and_warns(tmp_path, monkeypatch):
    (tmp_path / "sys.inpcrd").write_text("built")
    monkeypatch.setattr(build.subprocess, "run", _fake_run(False))
    log = ChangeLog()
    assert build.relax_hydrogens(tmp_path, log) is False
    assert (tmp_path / "sys.inpcrd").read_text() == "built" and log.warnings


def test_missing_sander_is_not_fatal(tmp_path, monkeypatch):
    (tmp_path / "sys.inpcrd").write_text("built")

    def boom(*a, **k):
        raise FileNotFoundError("sander")

    monkeypatch.setattr(build.subprocess, "run", boom)
    assert build.relax_hydrogens(tmp_path, ChangeLog()) is False
