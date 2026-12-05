"""End to end with the real worker child: upload a synthetic CSV, train, read the result, report, figures, predictions.
Needs RDKit, scikit-learn, pandas and matplotlib (run on the Lambda test environment, skipped elsewhere)."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time
from uuid import uuid4

import pytest

pytest.importorskip("pandas")
pytest.importorskip("rdkit")
pytest.importorskip("sklearn")
pytest.importorskip("matplotlib")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from qsar_support import b64, csv_body, csv_text, synthetic_rows  # noqa: E402

from backend.qsar import chembl, limits, ratelimit, router, runner, store  # noqa: E402
from backend.qsar.auth import current_user  # noqa: E402
from backend.schemas.interfaces import UserCtx  # noqa: E402

ROWS = random.Random(1).sample(synthetic_rows(), 260)  # noqa: S311 - test data


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "qsar"))
    monkeypatch.delenv("METIS_QSAR_FETCH", raising=False)
    app = FastAPI()
    app.include_router(router)
    uid = uuid4()
    app.dependency_overrides[current_user] = lambda: UserCtx(id=uid, tier="free", email_verified=True)
    app.dependency_overrides[ratelimit.qsar_limit] = lambda: None
    app.dependency_overrides[ratelimit.qsar_predict_limit] = lambda: None
    c = TestClient(app)
    c.uid = uid  # type: ignore[attr-defined]
    return c


def _wait(c, jid, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/qsar/jobs/{jid}").json()
        if j["state"] in ("done", "failed"):
            return j, time.time() - t0
        time.sleep(0.3)
    raise AssertionError("job did not finish")


def _run(c, **over):
    r = c.post("/qsar/jobs", json=csv_body(ROWS, **over))
    assert r.status_code == 202, r.text
    return r.json()["id"]


def test_csv_job_lifecycle_and_result_contract(client):
    c = client
    jid = _run(c)
    j, secs = _wait(c, jid)
    assert j["state"] == "done", j
    res = j["result"]
    assert set(res) == {
        "n_train",
        "n_test",
        "best_model",
        "metrics",
        "beats_baseline",
        "coverage",
        "domain_threshold",
        "curation",
        "attribution",
        "warnings",
    }
    used = res["n_train"] + res["n_test"]  # unique structures after curation (equivalent SMILES merge)
    assert 0.5 * len(ROWS) < used <= len(ROWS) and res["n_test"] > 0
    m = res["metrics"]
    assert set(m) == {"rmse", "r2", "baseline_rmse", "y_random_r2"}
    assert (
        res["beats_baseline"] is True and m["rmse"] < 0.8 * m["baseline_rmse"] and m["r2"] > 0.2
    )  # real signal is found
    assert m["y_random_r2"] < m["r2"]  # shuffled labels do worse than the real fit
    assert 0.0 <= res["coverage"] <= 1.0 and res["domain_threshold"] > 0
    assert res["attribution"] is None and isinstance(res["warnings"], list)
    assert [s["step"] for s in res["curation"]] and all(
        isinstance(s["removed"], int) for s in res["curation"]
    )
    json.dumps(res, allow_nan=False)  # strict JSON: no NaN or Infinity can reach a browser

    # list
    listed = c.get("/qsar/jobs").json()["jobs"]
    assert listed[0]["id"] == jid and listed[0]["state"] == "done" and listed[0]["n_rows"] == used
    # report and figures
    rep = c.get(f"/qsar/jobs/{jid}/report.md")
    assert rep.status_code == 200 and "## Limitations" in rep.text and "Model comparison" in rep.text
    assert "CC BY-SA" not in rep.text  # own data: no ChEMBL attribution
    for name in limits.FIGURES:
        png = c.get(f"/qsar/jobs/{jid}/figure/{name}.png")
        assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n" and len(png.content) > 2000
    # predictions
    r = c.post(
        f"/qsar/jobs/{jid}/predict",
        json={"smiles": ["Clc1ccccc1F", "CCOc1ccc(Cl)cc1", "not a smiles", "C1CC2CCC1CC2N(C)C(=O)OCC"]},
    )
    assert r.status_code == 200
    preds = r.json()["predictions"]
    assert [p["smiles"] for p in preds][2] == "not a smiles"
    ok = preds[0]
    assert set(ok) == {
        "smiles",
        "canonical",
        "prediction",
        "lower",
        "upper",
        "in_domain",
        "nearest_similarity",
        "note",
    }
    assert (
        ok["lower"] < ok["prediction"] < ok["upper"] and 4 < ok["prediction"] < 10 and ok["in_domain"] is True
    )
    assert preds[2]["prediction"] is None and preds[2]["note"]
    assert (
        preds[3]["in_domain"] is False and preds[3]["note"]
    )  # a bicyclic carbamate is far from the aromatics
    assert "attribution" not in r.json()
    # job folder holds what the worker wrote, with a private model file
    d = store.job_dir(str(c.uid), jid)
    assert oct((d / "run" / "model.joblib").stat().st_mode & 0o777) == "0o600"
    assert "secret note" not in (d / "input.csv").read_text()
    # delete
    assert c.delete(f"/qsar/jobs/{jid}").status_code == 204 and c.get(f"/qsar/jobs/{jid}").status_code == 404


def test_fast_preset_finishes_well_inside_its_cap(client):
    """Generous bound (a loaded CI box is slower than the Lambda machine): 260 rows in under a third of the cap."""
    jid = _run(client, preset="fast")
    j, secs = _wait(client, jid)
    assert j["state"] == "done" and secs < limits.TIMEOUTS_S["fast"] / 3, secs


def test_standard_preset_and_cluster_split_run(client):
    jid = _run(client, preset="standard", split="cluster")
    j, _ = _wait(client, jid)
    assert j["state"] == "done" and j["result"]["best_model"] in ("mean", "ridge", "rf", "gbm", "svr")
    meta = store.read_meta(store.job_dir(str(client.uid), jid))
    m = json.loads((store.job_dir(str(client.uid), jid) / "run" / "metrics.json").read_text())
    assert (
        m["config"]["split"] == "cluster" and len(m["models"]) == 5 and m["y_randomization"]["n_runs"] == 20
    )
    assert meta["params"]["preset"] == "standard"


def test_units_and_log_transform_all_reach_the_same_pactivity(client):
    """nM, uM and "raw" (already pActivity) tables of the same data give matching models."""
    out = {}
    for name, over, rows_unit in (
        ("nM", {}, "nM"),
        ("uM", {"value_unit": "uM"}, "uM"),
        ("raw", {"value_unit": "raw", "log_transform": False}, "raw"),
        ("molar", {"value_unit": "raw", "log_transform": True}, "M"),
    ):
        text = (
            csv_text(ROWS, "raw")
            if rows_unit == "raw"
            else csv_text(ROWS, "nM" if rows_unit == "nM" else "uM")
        )
        if rows_unit == "M":
            text = csv_text(ROWS, "nM")  # nM numbers divided by 1e9 below
            lines = text.splitlines()
            head, body = lines[0], [ln.split(",") for ln in lines[1:]]
            text = (
                head + "\n" + "\n".join(",".join([a, b, f"{float(c) / 1e9:.6g}", d]) for a, b, c, d in body)
            )
        jid = _run(client, csv_b64=b64(text), **over)
        j, _ = _wait(client, jid)
        assert j["state"] == "done", (name, j)
        out[name] = j["result"]["metrics"]["rmse"]
    base = out["nM"]
    for k, v in out.items():
        assert v == pytest.approx(base, abs=0.05), (k, out)  # same data, same split: the same model quality


def test_failures_have_codes_and_never_echo_the_input(client):
    sentinel = "ZZSECRETSMILES"
    bad = "SMILES,IC50\n" + "".join(
        f"{sentinel}{i},5\n" for i in range(80)
    )  # passes the upload check, nothing parses
    jid = client.post("/qsar/jobs", json=csv_body(csv_b64=b64(bad))).json()["id"]
    j, _ = _wait(client, jid)
    assert j["state"] == "failed" and j["error_code"] == "too_few" and sentinel not in json.dumps(j)
    assert "result" not in j
    assert client.get(f"/qsar/jobs/{jid}/report.md").status_code == 409


@pytest.mark.skipif(
    os.environ.get("METIS_BURST_MODE", "off") not in ("", "off"),
    reason="asserts the local sandbox's own limits",
)
def test_a_job_over_its_time_cap_is_killed_and_failed(client, monkeypatch):
    monkeypatch.setitem(limits.TIMEOUTS_S, "fast", 1)
    jid = _run(client)
    j, _ = _wait(client, jid, 60)
    assert j["state"] == "failed" and j["error_code"] == "timeout"


@pytest.mark.skipif(
    os.environ.get("METIS_BURST_MODE", "off") not in ("", "off"),
    reason="asserts the local sandbox's own limits",
)
def test_a_job_over_its_memory_cap_fails_with_a_fixed_code(client, monkeypatch):
    monkeypatch.setattr(limits, "CHILD_MEM_BYTES", 150 * 1024**2)
    jid = _run(client)
    j, _ = _wait(client, jid, 90)
    assert j["state"] == "failed" and j["error_code"] in ("limit", "job_failed")


def test_the_cluster_split_cap_is_a_clean_error(tmp_path, monkeypatch):
    """The cap is checked in the worker (in-process here, so the patched limit applies)."""
    from backend.qsar import csvcheck, worker

    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "qsar"))
    monkeypatch.setattr(limits, "CLUSTER_MAX_STRUCTURES", 50)
    _, d = store.new_job(
        str(uuid4()), {"source": "csv", "preset": "fast", "split": "cluster", "value_unit": "nM"}
    )
    (d / "input.csv").write_bytes(csvcheck.validate(b64(csv_text(ROWS)), "SMILES", "IC50"))
    with pytest.raises(worker.JobError) as e:
        worker._train(d)
    assert e.value.code == "too_large" and "scaffold" in e.value.message


# ------------------------------------------------------------------------------------------------ sandbox


def test_the_child_environment_holds_no_secrets(monkeypatch, tmp_path):
    for k in (
        "METIS_SECRET_KEY",
        "METIS_DATABASE_URL",
        "METIS_REDIS_URL",
        "METIS_OBJECT_STORE_SECRET_KEY",
        "AWS_SECRET_ACCESS_KEY",
    ):
        monkeypatch.setenv(k, "topsecret")
    env = runner._child_env(tmp_path)
    assert "topsecret" not in "".join(env.values()) and not [
        k for k in env if "SECRET" in k or "DATABASE" in k
    ]
    assert env["MPLCONFIGDIR"].startswith(str(tmp_path)) and env["OMP_NUM_THREADS"] == str(
        limits.CHILD_THREADS
    )


def test_the_child_cannot_open_a_network_connection():
    code = (
        "import sys; sys.path.insert(0, __ROOT__)\n"
        "from backend.qsar import worker\n"
        "worker._block_network()\n"
        "import socket\n"
        "for fn in (lambda: socket.create_connection(('127.0.0.1', 9), 1), lambda: socket.getaddrinfo('example.com', 80),\n"
        "           lambda: socket.socket().connect(('127.0.0.1', 9))):\n"
        "    try:\n        fn()\n    except OSError as e:\n        assert 'disabled' in str(e)\n    else:\n        raise SystemExit('connected')\n"
        "print('blocked')\n"
    ).replace("__ROOT__", repr(worker_root()))
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert r.stdout.strip() == "blocked", r.stderr[-500:]


def worker_root():
    from backend.qsar import worker

    return worker.ROOT


# ------------------------------------------------------------------------------------------------ ChEMBL


def _fake_chembl(rows, release="ChEMBL_35"):
    """A fake network serving `rows` as ChEMBL activity pages (plus censored and unusable records)."""
    acts = []
    for i, (smi, p) in enumerate(rows):
        acts.append(
            {
                "molecule_chembl_id": f"CHEMBL{i}",
                "canonical_smiles": smi,
                "standard_type": "IC50",
                "standard_relation": "=",
                "standard_value": f"{10 ** (9 - p):.6g}",
                "standard_units": "nM",
                "assay_chembl_id": f"CHEMBL_A{i % 5}",
            }
        )
    acts.append({**acts[0], "standard_relation": ">", "molecule_chembl_id": "CHEMBLx1"})
    acts.append({**acts[1], "standard_units": "ug.mL-1", "molecule_chembl_id": "CHEMBLx2"})
    calls = []

    def get(url, max_bytes, timeout):
        calls.append(url)
        if url.endswith("status.json"):
            return json.dumps({"chembl_db_version": release}).encode()
        offset = int(url.split("offset=")[1]) if "offset=" in url else 0
        page = acts[offset : offset + 100]
        nxt = f"/chembl/api/data/activity.json?offset={offset + 100}" if offset + 100 < len(acts) else None
        return json.dumps({"activities": page, "page_meta": {"next": nxt}}).encode()

    return get, calls


def test_chembl_job_carries_the_attribution_everywhere(client, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")
    get, calls = _fake_chembl(ROWS)
    monkeypatch.setattr(chembl, "urllib_http_get", get)
    monkeypatch.setattr(ratelimit, "fetch_limit", lambda request, user: None)
    r = client.post(
        "/qsar/jobs", json={"source": "chembl", "chembl_target": "CHEMBL203", "activity_type": "IC50"}
    )
    assert r.status_code == 202
    jid = r.json()["id"]
    j, _ = _wait(client, jid)
    assert j["state"] == "done", j
    att = j["result"]["attribution"]
    assert att and "CHEMBL203" in att and "ChEMBL_35" in att and "CC BY-SA 3.0" in att
    assert "https://creativecommons.org/licenses/by-sa/3.0/" in att
    rep = client.get(f"/qsar/jobs/{jid}/report.md").text
    assert att in rep and rep.count("CC BY-SA 3.0") >= 2  # at the top and in the closing section
    for name in limits.FIGURES:
        png = client.get(f"/qsar/jobs/{jid}/figure/{name}.png").content
        assert b"CC BY-SA 3.0" in png  # the licence is stored in the image metadata
    pr = client.post(f"/qsar/jobs/{jid}/predict", json={"smiles": ["Clc1ccccc1F"]}).json()
    assert pr["attribution"] == att and pr["predictions"][0]["prediction"] is not None
    # the censored (">") record and the unusable unit were removed in curation and counted
    steps = {s["step"]: s["removed"] for s in j["result"]["curation"]}
    assert steps["Censored measurement (relation other than =)"] == 1
    assert steps["Missing, non-numeric or non-positive value"] == 1
    assert calls and all(u.startswith("https://www.ebi.ac.uk/chembl/api/data/") for u in calls)
    assert not (store.job_dir(str(client.uid), jid) / "run" / "model.joblib").is_symlink()


def test_chembl_failure_is_reported_as_a_fixed_code(client, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")

    def down(url, max_bytes, timeout):
        raise chembl.Transient

    monkeypatch.setattr(chembl, "urllib_http_get", down)
    monkeypatch.setattr(chembl.time, "sleep", lambda s: None)
    monkeypatch.setattr(ratelimit, "fetch_limit", lambda request, user: None)
    jid = client.post("/qsar/jobs", json={"source": "chembl", "chembl_target": "CHEMBL203"}).json()["id"]
    j, _ = _wait(client, jid, 60)
    assert j["state"] == "failed" and j["error_code"] == "fetch_failed" and "result" not in j
