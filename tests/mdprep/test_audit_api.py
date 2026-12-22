"""Audit endpoints, persistence, staleness and the change-log record; the audit is optional and never blocks a build."""

import base64
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import protein, router, runner, store, tools
from backend.mdprep.audit import api as audit_api
from backend.mdprep.audit import engine
from backend.mdprep.audit.schema import AuditReport, Counts, Fault
from backend.mdprep.auth import current_user
from backend.mdprep.changelog import ChangeLog
from backend.mdprep.errors import MdprepError
from backend.mdprep.inspect import Report
from backend.mdprep.prepare import Options, _record_audit
from backend.schemas.interfaces import UserCtx

USER = UserCtx(id=uuid4(), tier="free", email_verified=True)
OTHER = UserCtx(id=uuid4(), tier="free", email_verified=True)
MARKER = "SECRET-MARKER-7431"
OPTIONS = ["cap", "model_loop", "acknowledge"]


def _gap(decision=None) -> Fault:
    return Fault(
        id="chain_gap:A:5", code="chain_gap", severity="blocker", scope="protein", chain="A",
        residues=[3, 4], metrics={"gap_length": 2, "dist_to_ligand_a": 9.5}, options=OPTIONS, decision=decision,
    )  # fmt: skip


def _report(decision=None) -> AuditReport:
    undecided = 0 if decision else 1
    return AuditReport(
        structure_id="x", checks_run=21, checks_total=21, counts=Counts(blocker=1, undecided=undecided),
        gate="open" if decision else "closed", faults=[_gap(decision)], strips=[],
    )  # fmt: skip


def _fake_run_audit(inp, decisions=None):
    decisions = decisions or {}
    for fid, option in decisions.items():
        if fid != "chain_gap:A:5" or option not in OPTIONS:
            raise MdprepError("bad_decision", "The decision is not valid.", 422)
    return _report(decisions.get("chain_gap:A:5"))


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "submit", lambda op, d: None)
    monkeypatch.setattr(tools, "missing", lambda needs: [])
    monkeypatch.setattr(engine, "run_audit", _fake_run_audit)


def _client(user=USER):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


def _job(user=USER, text=f"ATOM      1  N   ALA A   1       0.0 0.0 0.0\nREMARK {MARKER}\n"):
    jid, d = store.new_job(str(user.id), "inspect", {})
    store.write_input(d, "input.pdb", text.encode())
    store.update_meta(d, state="done")
    return jid, d


def test_audit_is_owner_scoped():
    jid, _ = _job()
    other = _client(OTHER)
    assert other.post(f"/mdprep/jobs/{jid}/audit", json={}).status_code == 404
    assert other.get(f"/mdprep/jobs/{jid}/audit").status_code == 404
    assert other.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {}}).status_code == 404


def test_audit_is_stored_and_retrievable():
    jid, d = _job()
    c = _client()
    assert c.get(f"/mdprep/jobs/{jid}/audit").json()["detail"]["code"] == "no_audit"
    r = c.post(f"/mdprep/jobs/{jid}/audit", json={"ph": 7.4})
    assert r.status_code == 200 and (d / "audit.json").is_file()
    got = c.get(f"/mdprep/jobs/{jid}/audit").json()
    assert got == r.json() and got["stale"] is False and got["report"]["faults"][0]["id"] == "chain_gap:A:5"


def test_decisions_are_persisted_validated_and_kept_on_rerun():
    jid, _ = _job()
    c = _client()
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    bad = c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {"chain_gap:A:5": MARKER}})
    assert (
        bad.status_code == 422 and bad.json()["detail"]["code"] == "bad_decision" and MARKER not in bad.text
    )
    ok = c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {"chain_gap:A:5": "cap"}})
    assert ok.json()["report"]["faults"][0]["decision"] == "cap"
    assert c.get(f"/mdprep/jobs/{jid}/audit").json()["report"]["gate"] == "open"
    again = c.post(f"/mdprep/jobs/{jid}/audit", json={}).json()
    assert again["report"]["faults"][0]["decision"] == "cap"


def test_decisions_body_is_bounded():
    jid, _ = _job()
    c = _client()
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    too_many = {f"f{i}": "cap" for i in range(501)}
    assert c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": too_many}).status_code == 422
    assert c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {}, "x": 1}).status_code == 422


def test_responses_never_echo_the_upload():
    jid, _ = _job()
    c = _client()
    texts = [
        c.post(f"/mdprep/jobs/{jid}/audit", json={}).text,
        c.get(f"/mdprep/jobs/{jid}/audit").text,
        c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {"chain_gap:A:5": "cap"}}).text,
    ]
    assert all(MARKER not in t for t in texts)


def test_a_changed_input_or_ph_marks_the_audit_stale_without_blocking():
    jid, d = _job()
    c = _client()
    c.post(f"/mdprep/jobs/{jid}/audit", json={"ph": 7.0})
    assert audit_api.fresh_report(d, 7.0)[0] is not None
    assert audit_api.fresh_report(d, 6.0) == (None, True)
    (d / "input.pdb").write_text("changed")
    assert c.get(f"/mdprep/jobs/{jid}/audit").json()["stale"] is True
    assert audit_api.fresh_report(d, 7.0) == (None, True)


def _build(d, folder="lig", mol2=b"mol2", frcmod=b"frcmod"):
    (d / folder).mkdir(parents=True, exist_ok=True)
    (d / folder / "LIG.mol2").write_bytes(mol2)
    (d / folder / "LIG.frcmod").write_bytes(frcmod)


@pytest.mark.parametrize("folder", ["lig", "run/lig"])
def test_the_built_topology_reaches_the_engine(monkeypatch, folder):
    seen = []
    monkeypatch.setattr(engine, "run_audit", lambda inp, decisions=None: seen.append(inp) or _report())
    jid, d = _job()
    c = _client()
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    _build(d, folder)
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    assert [i.ligand_topology for i in seen] == [None, d / folder / "LIG.mol2"]


def test_a_new_build_marks_an_earlier_audit_stale_and_a_rerun_clears_it():
    jid, d = _job()
    c = _client()
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    _build(d)
    assert c.get(f"/mdprep/jobs/{jid}/audit").json()["stale"] is True
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    assert c.get(f"/mdprep/jobs/{jid}/audit").json()["stale"] is False
    _build(d, frcmod=b"new parameters")
    assert c.get(f"/mdprep/jobs/{jid}/audit").json()["stale"] is True


def test_decisions_carry_over_only_while_the_build_is_unchanged():
    jid, d = _job()
    c = _client()
    _build(d)
    c.post(f"/mdprep/jobs/{jid}/audit", json={})
    c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {"chain_gap:A:5": "cap"}})
    assert c.post(f"/mdprep/jobs/{jid}/audit", json={}).json()["report"]["faults"][0]["decision"] == "cap"
    _build(d, mol2=b"rebuilt")
    assert c.post(f"/mdprep/jobs/{jid}/audit", json={}).json()["report"]["faults"][0]["decision"] is None


def test_no_audit_means_nothing_stored_and_not_stale():
    _, d = _job()
    assert audit_api.fresh_report(d, 7.0) == (None, False)


def _prepare_body(**extra):
    return {"file_b64": base64.b64encode(b"data_x\n").decode(), "filename": "a.cif", **extra}


def _submit(c, **extra):
    r = c.post("/mdprep/jobs", json=_prepare_body(**extra))
    assert r.status_code == 202
    d = store.job_dir(str(USER.id), r.json()["id"])
    store.update_meta(d, state="done")  # keep the active-job quota free
    return d


def test_prepare_is_accepted_without_an_audit_with_one_and_with_undecided_faults():
    jid, _ = _job()
    c = _client()
    assert not (_submit(c) / "audit.json").exists()
    c.post(f"/mdprep/jobs/{jid}/audit", json={})  # undecided fault, gate closed
    assert (_submit(c, audit_job=jid) / "audit.json").is_file()
    c.post(f"/mdprep/jobs/{jid}/audit/decisions", json={"decisions": {"chain_gap:A:5": "cap"}})
    assert (_submit(c, audit_job=jid) / "audit.json").is_file()


def test_prepare_cannot_take_another_users_audit():
    jid, _ = _job()
    assert _client(OTHER).post("/mdprep/jobs", json=_prepare_body(audit_job=jid)).status_code == 404


def _entries(log: ChangeLog) -> list[dict]:
    return [e.data for e in log.entries if e.data]


def test_record_audit_not_run_stale_overridden_reviewed():
    def record(**kw):
        log = ChangeLog()
        _record_audit(log, Options(source="x", out=None, **kw))  # type: ignore[arg-type]
        return _entries(log)

    assert record() == [{"audit": "not_run"}]
    assert record(audit_stale=True) == [{"audit": "stale"}]
    over = record(audit=_report())
    assert over == [{"audit": "overridden", "blocker": 1, "warning": 0, "info": 0, "undecided": 1}]
    done = record(audit=_report("cap"))
    assert done[0] == {
        "fault_id": "chain_gap:A:5", "code": "chain_gap", "option": "cap",
        "metrics": {"gap_length": 2, "dist_to_ligand_a": 9.5},
    }  # fmt: skip
    assert done[1]["audit"] == "reviewed" and done[1]["undecided"] == 0


def _pdb(*starts: int) -> str:
    out, serial = [], 1
    for k, x0 in enumerate(starts):
        for name, xyz in (("N", (x0, 0.0, 0.0)), ("CA", (x0 + 1.45, 0.3, 0.0)), ("C", (x0 + 2.5, 1.0, 0.0))):
            out.append(
                f"ATOM  {serial:5d} {name:<4} ALA A{k + 1:4d}    "
                f"{xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}  1.00  0.00           {name[0]}"
            )
            serial += 1
    return "\n".join(out) + "\n"


def _cap(tmp_path, audit, truncated=None):
    src = tmp_path / "in.pdb"
    src.write_text(_pdb(0.0, 3.8, 30.0, 33.8))  # residues 1, 2, then 3 and 4 beyond a break
    log = ChangeLog()
    protein.cap_and_split(src, tmp_path / "out.pdb", log, truncated or {}, audit)
    return log, (tmp_path / "out.pdb").read_text()


def _gap_audit(decision) -> AuditReport:
    f = _gap(decision).model_copy(update={"residues": [2, 3]})
    return _report().model_copy(update={"faults": [f]})


def test_a_break_with_a_cap_decision_is_capped_without_a_default_entry(tmp_path):
    log, text = _cap(tmp_path, _gap_audit("cap"))
    assert "ACE" in text and "NME" in text and _entries(log) == []


@pytest.mark.parametrize("audit", [None, _gap_audit(None), _gap_audit("model_loop")])
def test_a_break_without_a_cap_decision_is_capped_and_logged_as_default(tmp_path, audit):
    log, text = _cap(tmp_path, audit)
    assert "NME" in text
    assert _entries(log) == [
        {"code": "chain_gap", "option": "default_cap", "metrics": {"chain": "A", "gap_length": 0}}
    ]


def _report_truncated(first=1, last=4):
    return Report(
        pdb_id="X", title="", method="", resolution=None,
        protein_chains={"A": (first, last, 4)}, truncated={"A": (True, False)},
    )  # fmt: skip


def _terminus(decision) -> AuditReport:
    f = Fault(
        id="terminus_truncated:A:1", code="terminus_truncated", severity="warning", scope="protein",
        chain="A", residues=[0], options=["cap", "keep_native", "acknowledge"], decision=decision,
    )  # fmt: skip
    return _report().model_copy(update={"faults": [f]})


@pytest.mark.parametrize(
    ("decision", "capped", "logged"),
    [("cap", True, 0), ("keep_native", False, 0), (None, True, 1), ("acknowledge", True, 1)],
)
def test_a_truncated_terminus_follows_its_decision_or_logs_the_default(decision, capped, logged):
    log = ChangeLog()
    got = protein.resolve_termini(_report_truncated(), _terminus(decision), None, log)
    assert got == {"A": (capped, False)} and len(_entries(log)) == logged
    if logged:
        assert _entries(log)[0]["option"] == "default_cap"


def test_resolve_termini_without_an_audit_logs_the_default():
    log = ChangeLog()
    assert protein.resolve_termini(_report_truncated(), None, ["A"], log) == {"A": (True, False)}
    assert _entries(log)[0]["code"] == "terminus_truncated"


def test_change_log_decision_survives_a_json_round_trip():
    log = ChangeLog()
    log.decision("chain_gap", "cap", {"gap_length": 2}, "chain_gap:A:5")
    from dataclasses import asdict

    assert json.loads(json.dumps(asdict(log.entries[0])))["data"]["fault_id"] == "chain_gap:A:5"
    assert "metric.gap_length: 2" in log.to_markdown()
