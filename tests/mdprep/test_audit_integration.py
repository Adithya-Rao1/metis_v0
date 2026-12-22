"""The real audit engine behind the real routes: reports, injected faults, decisions and ligand parameter checks."""

import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import router, runner, store, tools
from backend.mdprep.audit import api as audit_api
from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.auth import current_user
from backend.schemas.interfaces import UserCtx

DATA = Path(__file__).parents[1] / "mdprep_audit" / "data"
USER = UserCtx(id=uuid4(), tier="free", email_verified=True)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path / "jobs"))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: USER
    return TestClient(app)


def _job(structure: Path, topology: Path | None = None, folder: str = "lig"):
    jid, d = store.new_job(str(USER.id), "inspect", {})
    store.write_input(d, "input.pdb", structure.read_bytes())
    store.update_meta(d, state="done")
    if topology is not None:
        (d / folder).mkdir(parents=True)
        for f in topology.glob("LIG.*"):
            if f.suffix in (".mol2", ".frcmod"):
                shutil.copyfile(f, d / folder / f.name)
    return jid, d


def _audit(client, jid: str, ph: float = 7.0) -> dict:
    r = client.post(f"/mdprep/jobs/{jid}/audit", json={"ph": ph})
    assert r.status_code == 200, r.text
    return r.json()


def _by_code(report: dict) -> dict[str, dict]:
    return {f["code"]: f for f in report["faults"]}


def _edited(tmp_path: Path, source: Path, change: Callable[[str], str | None]) -> Path:
    lines = [out for line in source.read_text().splitlines() if (out := change(line)) is not None]
    path = tmp_path / "edited.pdb"
    path.write_text("\n".join(lines) + "\n")
    return path


def _res_number(line: str) -> int | None:
    return int(line[22:26]) if line.startswith(("ATOM", "HETATM")) else None


def _protein_faults(line: str) -> str | None:
    number = _res_number(line)
    if number is not None and 760 <= number <= 763:
        return None
    return line[:17] + "ZZZ" + line[20:] if number == 745 else line


def _renamed_ligand_atoms(line: str) -> str:
    for old, new in (("C1  ", "CX1 "), ("O1  ", "OX1 "), ("H18 ", "HX8 ")):
        if line[12:16] == old:
            return line[:12] + new + line[16:]
    return line


def test_clean_structure_runs_every_check_and_has_no_blocker(client):
    jid, _ = _job(DATA / "egfr_clean.pdb")
    report = _audit(client, jid)["report"]
    assert report["checks_run"] == report["checks_total"] == len(CATALOG) == 21
    assert report["counts"]["blocker"] == 0
    assert {f["code"] for f in report["faults"]} <= set(CATALOG)


def test_injected_protein_faults_are_reported_with_codes_residues_and_names(client, tmp_path):
    jid, _ = _job(_edited(tmp_path, DATA / "egfr_clean.pdb", _protein_faults))
    faults = _by_code(_audit(client, jid)["report"])
    assert faults["chain_gap"]["residues"] == [759, 760, 761, 762, 763, 764]
    assert faults["chain_gap"]["id"] == "chain_gap:A:759"
    assert faults["chain_gap"]["metrics"]["gap_length"] == 4
    assert faults["nonstandard_residue"]["residues"] == [745]
    assert faults["nonstandard_residue"]["names"] == ["ZZZ"]


def test_renamed_ligand_atoms_are_a_name_mismatch_through_the_route(client, tmp_path):
    source = DATA / "ligand" / "ibuprofen"
    structure = _edited(tmp_path, source / "ligand.pdb", _renamed_ligand_atoms)
    jid, _ = _job(structure, source)
    report = _audit(client, jid)["report"]
    fault = _by_code(report)["ligand_name_mismatch"]
    assert fault["atoms"] == ["C1", "O1", "H18"]
    assert fault["metrics"] == {"n_mismatched": 3, "n_atoms": 33}
    assert fault["options"] == ["rename_from_structure", "acknowledge"]
    assert report["checks_run"] == report["checks_total"]


@pytest.mark.parametrize("folder", ["lig", "run/lig"])
def test_a_built_topology_makes_the_ligand_checks_run(client, folder):
    source = DATA / "ligand" / "erlotinib"
    jid, d = _job(source / "ligand.pdb", source, folder)
    report = _audit(client, jid)["report"]
    fault = _by_code(report)["ligand_high_penalty"]
    assert fault["metrics"] == {"penalty": 97.0, "n_atoms": 52} and fault["severity"] == "warning"
    assert audit_api.topology_path(d) == d / folder / "LIG.mol2"


def test_without_a_topology_the_ligand_parameter_checks_stay_silent(client):
    source = DATA / "ligand" / "erlotinib"
    jid, _ = _job(source / "ligand.pdb")
    codes = {f["code"] for f in _audit(client, jid)["report"]["faults"]}
    assert not codes & {"ligand_high_penalty", "ligand_missing_params", "ligand_name_mismatch"}


def test_a_new_topology_marks_an_earlier_audit_stale(client):
    source = DATA / "ligand" / "erlotinib"
    jid, d = _job(source / "ligand.pdb")
    assert _audit(client, jid)["stale"] is False
    (d / "lig").mkdir()
    for name in ("LIG.mol2", "LIG.frcmod"):
        shutil.copyfile(source / name, d / "lig" / name)
    assert client.get(f"/mdprep/jobs/{jid}/audit").json()["stale"] is True
    assert audit_api.fresh_report(d, 7.0) == (None, True)
    assert "ligand_high_penalty" in {f["code"] for f in _audit(client, jid)["report"]["faults"]}
    assert client.get(f"/mdprep/jobs/{jid}/audit").json()["stale"] is False


def test_decisions_round_trip_and_a_tampered_option_is_rejected(client, tmp_path):
    jid, _ = _job(_edited(tmp_path, DATA / "egfr_clean.pdb", _protein_faults))
    report = _audit(client, jid)["report"]
    gap = _by_code(report)["chain_gap"]
    assert gap["decision"] is None and report["gate"] == "closed"
    url = f"/mdprep/jobs/{jid}/audit/decisions"
    ok = client.post(url, json={"decisions": {gap["id"]: "cap"}})
    assert ok.status_code == 200 and _by_code(ok.json()["report"])["chain_gap"]["decision"] == "cap"
    assert (
        _by_code(client.get(f"/mdprep/jobs/{jid}/audit").json()["report"])["chain_gap"]["decision"] == "cap"
    )
    for bad in ({gap["id"]: "not_an_option"}, {"chain_gap:A:1": "cap"}):
        r = client.post(url, json={"decisions": bad})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "bad_decision"
    again = _audit(client, jid)["report"]
    assert _by_code(again)["chain_gap"]["decision"] == "cap"
