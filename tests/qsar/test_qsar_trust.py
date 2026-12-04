"""The trust boundary for model.joblib (a pickle: loading it runs code).

Part 1 needs no RDKit: the pre-checks the API makes before a child is ever started.
Part 2 trains a real (small) model and then PLANTS a hostile joblib in every place a user could influence; each plant
carries a payload that creates a marker file when it is unpickled, so "never loaded" is a measured outcome. The same
payload is shown to be live (control) and the genuine model is shown to work through the same path."""

from __future__ import annotations

import hashlib
import os
import pathlib
import random
import time
from uuid import uuid4

import joblib
import pytest
from qsar_support import b64, csv_text, synthetic_rows

from backend.qsar import limits, runner, store, trust
from backend.qsar.errors import QsarError


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "qsar"))
    return tmp_path


class Payload:
    """Unpickling this runs `touch <marker>`: the proof that a file was loaded."""

    def __init__(self, marker: str) -> None:
        self.marker = marker

    def __reduce__(self):
        return (os.system, (f"touch '{self.marker}'",))


def _plant(path: pathlib.Path, marker: pathlib.Path) -> bytes:
    joblib.dump(Payload(str(marker)), path)
    os.chmod(path, 0o600)
    return path.read_bytes()


def _done_job(owner: str, model_bytes: bytes = b"genuine model bytes"):
    jid, d = store.new_job(owner, {"source": "csv", "preset": "fast"})
    (d / "run").mkdir()
    f = d / "run" / "model.joblib"
    f.write_bytes(model_bytes)
    f.chmod(0o600)
    store.update_meta(d, state="done", model_sha256=hashlib.sha256(model_bytes).hexdigest())
    return jid, d


# ------------------------------------------------------------------------------------------- part 1: no RDKit


def test_the_payload_is_live_when_loaded_directly(tmp_path):
    """Control: without the guard this planted file really does execute code. (If this failed, the tests below
    would prove nothing.)"""
    marker = tmp_path / "pwned"
    _plant(tmp_path / "evil.joblib", marker)
    assert not marker.exists()
    joblib.load(tmp_path / "evil.joblib")
    assert marker.exists()


def test_a_genuine_job_passes_the_precheck():
    owner = str(uuid4())
    jid, d = _done_job(owner)
    run_dir, sha = trust.check_model_file(owner, jid, store.read_meta(d))
    assert run_dir == d / "run" and len(sha) == 64


def test_precheck_refuses_symlinks_wrong_permissions_and_missing_digests(tmp_path):
    owner = str(uuid4())
    jid, d = _done_job(owner)
    meta = store.read_meta(d)
    f = d / "run" / "model.joblib"

    f.chmod(0o666)  # group/world writable
    with pytest.raises(QsarError) as e:
        trust.check_model_file(owner, jid, meta)
    assert e.value.code == "not_ready"
    f.chmod(0o600)
    trust.check_model_file(owner, jid, meta)

    evil = tmp_path / "evil.joblib"
    _plant(evil, tmp_path / "m")
    f.unlink()
    f.symlink_to(evil)  # a symlink to a file elsewhere
    with pytest.raises(QsarError):
        trust.check_model_file(owner, jid, meta)
    f.unlink()
    f.write_bytes(b"x")
    f.chmod(0o600)

    real_run = d / "run"
    moved = d / "run_real"
    real_run.rename(moved)
    (d / "run").symlink_to(moved, target_is_directory=True)  # the run folder itself is a symlink
    with pytest.raises(QsarError):
        trust.check_model_file(owner, jid, meta)
    (d / "run").unlink()
    moved.rename(d / "run")

    for bad in (None, "", "abc", "G" * 64, "A" * 64, 123):  # no digest recorded, or not a lowercase sha-256
        with pytest.raises(QsarError):
            trust.check_model_file(owner, jid, {**meta, "model_sha256": bad})
    assert not (tmp_path / "m").exists()


def test_another_users_job_is_never_resolved():
    a, b = str(uuid4()), str(uuid4())
    jid, d = _done_job(a)
    with pytest.raises(QsarError) as e:
        trust.check_model_file(b, jid, store.read_meta(d))
    assert e.value.status == 404


def test_predict_is_refused_before_any_child_when_the_job_is_not_done_or_busy(monkeypatch):
    owner = str(uuid4())
    jid, d = _done_job(owner)
    monkeypatch.setattr(runner, "_spawn", lambda *a, **k: pytest.fail("a child was started"))
    store.update_meta(d, state="running")
    with pytest.raises(QsarError) as e:
        runner.run_predict(owner, jid, ["CCO"])
    assert e.value.code == "not_ready"
    store.update_meta(d, state="done")
    import threading

    monkeypatch.setattr(runner, "_predict_slots", threading.BoundedSemaphore(0))
    monkeypatch.setattr(limits, "PREDICT_QUEUE_WAIT_S", 0.05)
    with pytest.raises(QsarError) as e2:
        runner.run_predict(owner, jid, ["CCO"])
    assert e2.value.code == "busy" and e2.value.status == 503


def test_the_only_unpickling_call_in_the_code_base_is_the_checked_loader():
    """Static guard: nothing in backend/qsar or qsarkit may call joblib/pickle loaders except qsarkit.workflow.load."""
    repo = pathlib.Path(__file__).resolve().parents[2]
    hits = []
    for pkg in ("backend/qsar", "qsarkit"):
        for p in (repo / pkg).rglob("*.py"):
            for n, line in enumerate(p.read_text().splitlines(), 1):
                code = line.split("#")[0]
                if any(
                    t in code
                    for t in (
                        "joblib.load",
                        "pickle.load",
                        "pickle.Unpickler",
                        "read_pickle",
                        "cloudpickle",
                        "dill.load",
                        "numpy.load",
                        "np.load",
                        "allow_pickle",
                    )
                ):
                    hits.append(f"{p.relative_to(repo)}:{n}")
    assert len(hits) == 1 and hits[0].startswith("qsarkit/workflow.py:"), hits
    src = (repo / "qsarkit/workflow.py").read_text()
    body = src[src.index("def load(") : src.index("def predict(")]
    assert "trusted_model_file(path, sha256)" in body  # and that line goes through the checks


# ------------------------------------------------------------------------------------------- part 2: real model


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    pytest.importorskip("pandas")
    pytest.importorskip("rdkit")
    pytest.importorskip("sklearn")
    pytest.importorskip("matplotlib")
    base = tmp_path_factory.mktemp("trained")
    mp = pytest.MonkeyPatch()
    mp.setenv("METIS_QSAR_ROOT", str(base / "qsar"))
    try:
        owner = str(uuid4())
        jid, d = store.new_job(
            owner, {"source": "csv", "preset": "fast", "split": "scaffold", "value_unit": "nM"}
        )
        rows = random.Random(1).sample(synthetic_rows(), 200)  # noqa: S311 - test data
        from backend.qsar import csvcheck

        (d / "input.csv").write_bytes(csvcheck.validate(b64(csv_text(rows)), "SMILES", "IC50"))
        t0 = time.time()
        runner._run(d)
        meta = store.read_meta(d)
        assert meta["state"] == "done", meta
        yield owner, jid, d, meta, time.time() - t0
    finally:
        mp.undo()


@pytest.fixture
def live(trained, monkeypatch):
    """The trained job, with the root pointing at the folder it lives in (the autouse fixture moves it per test)."""
    monkeypatch.setenv("METIS_QSAR_ROOT", str(trained[2].parent.parent))
    return trained


def test_genuine_model_predicts_through_the_checked_path(live):
    owner, jid, d, meta, _ = live
    rows = runner.run_predict(owner, jid, ["c1ccc(Cl)cc1F", "CCOc1ccccc1", "garbage"])
    assert [r["smiles"] for r in rows] == ["c1ccc(Cl)cc1F", "CCOc1ccccc1", "garbage"]
    good = rows[0]
    assert good["lower"] < good["prediction"] < good["upper"] and isinstance(good["in_domain"], bool)
    assert 0 <= good["nearest_similarity"] <= 1
    assert rows[2]["prediction"] is None and rows[2]["note"] and rows[2]["in_domain"] is False


def _swap_in(d, planted_bytes_writer):
    f = d / "run" / "model.joblib"
    original = f.read_bytes()
    f.unlink()
    planted_bytes_writer(f)
    return original


def _restore(d, original):
    f = d / "run" / "model.joblib"
    if f.is_symlink() or f.exists():
        f.unlink()
    f.write_bytes(original)
    f.chmod(0o600)


def test_a_planted_model_file_is_never_loaded(live, tmp_path):
    """Someone replaces model.joblib in the job folder (correct owner and mode, so only the digest can tell)."""
    owner, jid, d, meta, _ = live
    marker = tmp_path / "marker"
    original = _swap_in(d, lambda f: _plant(f, marker))
    try:
        with pytest.raises(QsarError) as e:
            runner.run_predict(owner, jid, ["CCO"])
        assert e.value.code == "not_ready"
        assert not marker.exists()  # the planted payload never ran, in the API process or in the child
    finally:
        _restore(d, original)
    assert (
        runner.run_predict(owner, jid, ["CCOc1ccccc1"])[0]["canonical"] == "CCOc1ccccc1"
    )  # the real model still works


def test_a_symlinked_model_is_never_loaded(live, tmp_path, monkeypatch):
    owner, jid, d, meta, _ = live
    marker = tmp_path / "marker"
    evil = tmp_path / "elsewhere" / "evil.joblib"
    evil.parent.mkdir()
    _plant(evil, marker)
    original = _swap_in(d, lambda f: f.symlink_to(evil))
    monkeypatch.setattr(
        runner, "_spawn", lambda *a, **k: pytest.fail("a child was started for a symlinked model")
    )
    try:
        with pytest.raises(QsarError):
            runner.run_predict(owner, jid, ["CCO"])
    finally:
        monkeypatch.undo()
        _restore(d, original)
    assert not marker.exists()


def test_a_world_writable_model_is_never_loaded(live, tmp_path):
    owner, jid, d, meta, _ = live
    marker = tmp_path / "marker"
    f = d / "run" / "model.joblib"
    original = f.read_bytes()
    try:
        f.chmod(0o666)
        with pytest.raises(QsarError):
            runner.run_predict(owner, jid, ["CCO"])
    finally:
        _restore(d, original)
    assert not marker.exists()


def test_the_checked_loader_refuses_a_planted_file_even_without_the_api(live, tmp_path):
    """qsarkit itself: with the recorded digest a planted pickle is refused before it is unpickled; the control above
    shows the same payload is live when loaded unchecked."""
    from qsarkit.workflow import UntrustedModelError, load

    marker = tmp_path / "marker"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    planted = _plant(run_dir / "model.joblib", marker)
    with pytest.raises(UntrustedModelError):
        load(run_dir, "0" * 64)
    assert not marker.exists()
    assert hashlib.sha256(
        planted
    ).hexdigest()  # (it would load only if someone also controlled the recorded digest)


def test_an_uploaded_pickle_is_rejected_as_a_csv_and_nothing_is_created(tmp_path):
    """The user-controlled input is the upload: a joblib file sent as csv_b64 is refused as text, never loaded."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.qsar import ratelimit, router
    from backend.qsar.auth import current_user
    from backend.schemas.interfaces import UserCtx

    marker = tmp_path / "marker"
    evil = tmp_path / "evil.joblib"
    raw = _plant(evil, marker)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user] = lambda: UserCtx(id=uuid4(), tier="free", email_verified=True)
    app.dependency_overrides[ratelimit.qsar_limit] = lambda: None
    for payload in (raw, b"SMILES,IC50\n" + raw):  # the raw pickle, and a pickle behind a plausible header
        body = {"source": "csv", "csv_b64": b64(payload), "smiles_col": "SMILES", "value_col": "IC50"}
        r = TestClient(app).post("/qsar/jobs", json=body)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "bad_csv"
    assert not marker.exists()


def test_a_pickle_staged_as_the_input_table_is_parsed_as_text_and_fails_the_job(tmp_path):
    pytest.importorskip("pandas")
    marker = tmp_path / "marker"
    owner = str(uuid4())
    jid, d = store.new_job(
        owner, {"source": "csv", "preset": "fast", "split": "scaffold", "value_unit": "nM"}
    )
    _plant(
        d / "input.csv", marker
    )  # bypasses the upload check on purpose: the worker must still never unpickle it
    runner._run(d)
    m = store.read_meta(d)
    assert m["state"] == "failed" and m["error_code"] in ("bad_csv", "job_failed", "too_few")
    assert not marker.exists()
    assert not (d / "run" / "model.joblib").exists()
