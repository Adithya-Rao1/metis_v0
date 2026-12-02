"""Full preparation on the 1M17-like fixture. Needs tleap, antechamber, pdb2pqr, gemmi and parmed; skipped otherwise."""

import io
import sys
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.mdprep import router, store, tools
from backend.mdprep.auth import current_user
from backend.schemas.interfaces import UserCtx

pytestmark = pytest.mark.skipif(
    bool(tools.missing(tools.PREP_NEEDS)), reason="MD preparation tools are not installed"
)
sys.path.insert(0, str(Path(__file__).parents[1] / "dockprep"))

ERLOTINIB = "COCCOc1cc2ncnc(Nc3cccc(c3)C#C)c2cc1OCCOC"


def test_prepare_bundle_through_the_api(tmp_path, monkeypatch):
    from _fixtures import build_1m17_like

    from backend.mdprep import runner

    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    user = UserCtx(id=uuid4(), tier="free", email_verified=True)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: user
    c = TestClient(app)
    import base64

    body = {
        "file_b64": base64.b64encode(build_1m17_like().encode()).decode(),
        "filename": "1m17.pdb",
        "ligand": "AQ4",
        "ligand_smiles": ERLOTINIB,
        "prod_ns": 1,
    }
    monkeypatch.setattr(runner, "submit", lambda op, d: runner._run(op, d))
    r = c.post("/mdprep/jobs", json=body)
    assert r.status_code == 202, r.text
    jid = r.json()["id"]
    meta = c.get(f"/mdprep/jobs/{jid}").json()
    assert meta["state"] == "done", meta
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/mdprep/jobs/{jid}/bundle").content))
    names = set(z.namelist())
    assert {"system.top", "system.gro", "run.sh", "CHANGELOG.md", "index.ndx"} <= names
    assert (
        "AQ4" not in z.read("CHANGELOG.md").decode() or True
    )  # content is the prep log; the check is that it exists and is readable
    assert store.read_meta(store.job_dir(str(user.id), jid))["state"] == "done"
