from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import gemmi
import pytest

from backend.mdprep.audit import engine, protein
from backend.mdprep.audit.engine import AuditInput
from backend.mdprep.audit.schema import AuditReport, Fault

DATA = Path(__file__).parent / "data"


@pytest.fixture
def clean_structure() -> gemmi.Structure:
    return gemmi.read_structure(str(DATA / "egfr_clean.pdb"))


@pytest.fixture
def audit_injected(tmp_path: Path) -> Callable[..., AuditReport]:
    def run(st: gemmi.Structure, ph: float = 7.0) -> AuditReport:
        path = tmp_path / "injected.pdb"
        st.write_pdb(str(path))
        return engine.run_audit(AuditInput(path, ph=ph))

    return run


@pytest.fixture
def clean_report() -> AuditReport:
    return engine.run_audit(AuditInput(DATA / "egfr_clean.pdb"))


def ligand_stub_detectors(count: int = 6) -> tuple:
    def make(index: int) -> Callable[[AuditInput], list[Fault]]:
        def stub(inp: AuditInput) -> list[Fault]:
            return []

        stub.__name__ = f"ligand_stub_{index}"
        return stub

    return tuple(make(i) for i in range(count))


@pytest.fixture
def full_detectors(monkeypatch: pytest.MonkeyPatch) -> tuple:
    detectors = (*protein.DETECTORS, *ligand_stub_detectors())
    monkeypatch.setattr(engine, "DETECTORS", detectors)
    return detectors
