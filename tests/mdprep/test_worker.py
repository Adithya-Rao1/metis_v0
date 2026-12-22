import sys
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("gemmi")
sys.path.insert(0, str(Path(__file__).parents[1] / "dockprep"))
from _fixtures import build_1m17_like  # noqa: E402

from backend.mdprep import runner, store  # noqa: E402


@pytest.fixture(autouse=True)
def md_root(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))


def _job(op, params, input_text=None, name="input.pdb"):
    jid, d = store.new_job(str(uuid4()), op, params)
    if input_text is not None:
        (d / name).write_text(input_text)
    return d


def test_inspect_describes_the_structure_in_a_child_process():
    d = _job("inspect", {"pdb_id": "1M17", "strip_glycans": False}, build_1m17_like())
    runner._run("inspect", d)
    meta = store.read_meta(d)
    assert meta["state"] == "done", meta
    assert meta["result"]["ok"] is True
    md = meta["result"]["markdown"]
    assert "- Chain A residues: 672-995" in md and "- Chain A modeled: 312" in md and "AQ4" in md and "- Chain A missing: 965-976" in md
    titles = [sec["title"] for sec in meta["result"]["sections"]]
    assert titles[:3] == ["Structure", "Protein chains", "Small molecules"]
    rows = dict(next(sec for sec in meta["result"]["sections"] if sec["title"] == "Protein chains")["items"])
    assert rows["Chain A residues"] == "672-995" and rows["Chain A modeled"] == 312 and rows["Chain A missing"] == "965-976"
    assert not any(";" in str(v) for v in rows.values())
    assert meta["result"]["ligands"] == ["AQ4"] and meta["result"]["chains"] == ["A"]


def test_hostile_input_fails_with_a_fixed_code_and_never_echoes_content():
    secret = "SECRET-CONTENT-9f3a"
    d = _job("inspect", {"pdb_id": ""}, f"ATOM  not a pdb line {secret}\n" * 3)
    runner._run("inspect", d)
    meta = store.read_meta(d)
    assert meta["state"] in ("done", "failed")
    assert secret not in str(meta)
    if meta["state"] == "failed":
        assert meta["error_code"] in {"job_failed", "limit", "refused"}


def test_child_death_without_a_result_marks_the_job_failed(monkeypatch):
    d = _job("inspect", {"pdb_id": ""}, "x")
    monkeypatch.setattr(
        runner, "_WORKER", str(Path(__file__))
    )  # a file that exits without touching meta.json
    runner._run("inspect", d)
    meta = store.read_meta(d)
    assert meta["state"] == "failed" and meta["error_code"] == "limit"


def test_timeout_marks_the_job_failed(monkeypatch, tmp_path):
    sleeper = tmp_path / "sleeper.py"
    sleeper.write_text("import time\ntime.sleep(30)\n")
    d = _job("inspect", {"pdb_id": ""}, "x")
    monkeypatch.setattr(runner, "_WORKER", str(sleeper))
    monkeypatch.setitem(runner.TIMEOUTS, "inspect", 1)
    runner._run("inspect", d)
    assert store.read_meta(d)["error_code"] == "timeout"


def test_prepare_without_the_amber_tools_fails_cleanly():
    import shutil

    if shutil.which("tleap"):
        pytest.skip("tleap installed: the full pipeline is covered by the tool-gated test")
    d = _job(
        "prepare",
        {"pdb_id": "1M17", "ligand": "AQ4", "ligand_smiles": "COCCOc1cc2ncnc(Nc3cccc(c3)C#C)c2cc1OCCOC"},
        build_1m17_like(),
    )
    runner._run("prepare", d)
    meta = store.read_meta(d)
    assert meta["state"] == "failed" and meta["error_code"] in {"job_failed", "limit", "refused"}
