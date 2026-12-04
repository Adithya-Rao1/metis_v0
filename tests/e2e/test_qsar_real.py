"""The QSAR page against the real backend (real QSAR routes, real worker, real qsarkit), not the mock: upload a CSV,
let the job run, read the verdict, predict, and delete. Needs RDKit, pandas and scikit-learn, so it runs where those
are installed (the Lambda test environment), and is skipped where they are not."""

from __future__ import annotations

import importlib.util
import sys

import pytest
from helpers import account

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "qsar"))
from qsar_support import csv_text, synthetic_rows  # noqa: E402

pytestmark = pytest.mark.skipif(
    any(importlib.util.find_spec(m) is None for m in ("rdkit", "pandas", "sklearn")),
    reason="needs rdkit, pandas and scikit-learn",
)


def test_upload_run_predict_and_delete_through_the_real_backend(make_page, stack):
    pg = make_page()
    account(pg, stack, "qsar")
    pg.goto(pg.base + "/qsar.html")
    pg.wait_for_selector("#qsar-frame:not([hidden])")  # /config reports qsar true, so the page is available
    assert "QSAR" in pg.inner_text("nav.nav")
    assert pg.locator("#chembl-opt").is_hidden()  # METIS_QSAR_FETCH is off, so no ChEMBL option
    pg.set_input_files(
        "#csv-file",
        {"name": "ic50.csv", "mimeType": "text/csv", "buffer": csv_text(synthetic_rows()).encode()},
    )
    pg.wait_for_function("document.getElementById('smiles-col').options.length > 1")
    pg.select_option("#smiles-col", "SMILES")
    pg.select_option("#value-col", "IC50")
    pg.select_option("#unit", "nM")
    pg.select_option("#preset", "fast")
    pg.click("#create")
    pg.wait_for_selector("[data-testid=verdict], #job-failed", timeout=240_000)
    assert pg.locator("#job-failed").count() == 0, pg.inner_text("#job-status")
    verdict = pg.inner_text("[data-testid=verdict]").lower()
    assert "baseline" in verdict
    assert pg.locator("#figures img").count() >= 1
    for img in pg.locator("#figures img").all():
        assert img.evaluate(
            "i => i.complete && i.naturalWidth > 0"
        )  # the figure names match what the server serves
    pg.fill("#smiles-in", "c1ccccc1O\nnot a smiles")
    pg.click("#predict-btn")
    pg.wait_for_selector("#pred-table tbody tr")
    rows = pg.locator("#pred-table tbody tr")
    assert rows.count() == 2
    assert rows.nth(1).get_attribute("data-domain") == "out"  # the unreadable one is marked, not hidden
    pg.click("#delete-job")
    pg.click("#cd-ok")
    pg.wait_for_function(
        "document.querySelectorAll('#jobs tbody tr').length === 0 || !document.getElementById('detail-panel') || document.getElementById('detail-panel').hidden"
    )
