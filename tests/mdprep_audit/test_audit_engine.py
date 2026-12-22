from __future__ import annotations

import pytest
from audit_inject import DATA

from backend.mdprep.audit import engine
from backend.mdprep.audit.catalog import CATALOG
from backend.mdprep.audit.engine import AuditInput
from backend.mdprep.audit.schema import Fault
from backend.mdprep.errors import MdprepError

CLEAN = AuditInput(DATA / "egfr_clean.pdb")


def crashing(inp: AuditInput) -> list[Fault]:
    raise RuntimeError("detector failed")


def invented_code(inp: AuditInput) -> list[Fault]:
    return [Fault(id="x:A:1", code="not_in_catalog", severity="info", scope="protein")]


def decide_all(report, option_index: int = 0) -> dict[str, str]:
    return {f.id: f.options[option_index] for f in report.faults if f.severity != "info"}


def test_stub_set_covers_the_catalog(full_detectors):
    assert len(full_detectors) == len(CATALOG)


def test_crashed_detector_closes_the_gate(full_detectors, monkeypatch):
    monkeypatch.setattr(engine, "DETECTORS", (*full_detectors[1:], crashing))
    report = engine.run_audit(CLEAN)
    (crash,) = [f for f in report.faults if f.code == "unclassified"]
    assert (crash.severity, crash.scope, crash.metrics) == ("blocker", "system", {"detector": "crashing"})
    assert crash.options == ["acknowledge"]
    assert report.checks_run == report.checks_total - 1
    assert report.gate == "closed"


def test_acknowledged_crash_still_keeps_the_gate_closed(full_detectors, monkeypatch):
    monkeypatch.setattr(engine, "DETECTORS", (*full_detectors, crashing))
    decisions = decide_all(engine.run_audit(CLEAN), 0)
    report = engine.run_audit(CLEAN, {**decisions, "unclassified::crashing": "acknowledge"})
    assert report.counts.undecided == 0
    assert report.gate == "closed"


def test_detector_with_invented_code_is_treated_as_crashed(full_detectors, monkeypatch):
    monkeypatch.setattr(engine, "DETECTORS", (*full_detectors[1:], invented_code))
    report = engine.run_audit(CLEAN)
    assert [f.metrics for f in report.faults if f.code == "unclassified"] == [{"detector": "invented_code"}]
    assert not any(f.code == "not_in_catalog" for f in report.faults)


def test_unknown_fault_id_is_rejected(full_detectors):
    with pytest.raises(MdprepError) as exc:
        engine.run_audit(CLEAN, {"chain_gap:Z:1": "cap"})
    assert (exc.value.code, exc.value.status) == ("bad_decision", 422)


def test_option_outside_the_fault_options_is_rejected(full_detectors):
    fault = engine.run_audit(CLEAN).faults[0]
    with pytest.raises(MdprepError) as exc:
        engine.run_audit(CLEAN, {fault.id: "not_an_option"})
    assert (exc.value.code, exc.value.status) == ("bad_decision", 422)


def test_gate_opens_only_when_every_blocker_and_warning_is_decided(full_detectors):
    base = engine.run_audit(CLEAN)
    assert base.gate == "closed"
    assert base.counts.undecided == base.counts.blocker + base.counts.warning
    decisions = decide_all(base)
    last = next(iter(decisions))
    partial = engine.run_audit(CLEAN, {k: v for k, v in decisions.items() if k != last})
    assert (partial.gate, partial.counts.undecided) == ("closed", 1)
    done = engine.run_audit(CLEAN, decisions)
    assert (done.gate, done.counts.undecided) == ("open", 0)


def test_acknowledge_is_offered_on_every_fault(full_detectors):
    assert all(f.options[-1] == "acknowledge" for f in engine.run_audit(CLEAN).faults)


def test_report_is_deterministic_and_sorted(full_detectors):
    first, second = engine.run_audit(CLEAN), engine.run_audit(CLEAN)
    assert first.model_dump() == second.model_dump()
    rank = {"blocker": 0, "warning": 1, "info": 2}
    keys = [(rank[f.severity], f.chain or "", f.residues[0]) for f in first.faults]
    assert keys == sorted(keys)
    assert len({f.id for f in first.faults}) == len(first.faults)
