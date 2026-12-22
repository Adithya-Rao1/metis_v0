"""QSAR page (web/qsar.html + web/js/qsar.js) on the mock API (tests/web/mockapi.py QsarMockApi): form validation, job creation, polling to
done and failed, numeric result view, ChEMBL attribution, domain marking, delete confirm, flag-off state, nav, axe in light and dark, phone width.
Charts are in test_qsar_charts.py. The mock is layout data; a real backend is exercised elsewhere."""

import base64

import pytest
from a11y import audit, axe_audit
from mockapi import MockApi, QsarMockApi, install_qsar

NOISE = ("GL Driver", "GPU stall", "WebGL", "swiftshader", "SwiftShader")
CSV = "smiles,ic50_nM,name\n" + "\n".join(f"{'C' * (i % 5 + 1)}O,{10 + i},c{i}" for i in range(60)) + "\n"
SEEDED = "q0000000000000000000000000000099"


def _page(
    make_page, width=1280, scheme="light", qsar=None, flag=True, fetch=False, url="qsar.html", wait=True, **kw
):
    pg = make_page(
        width,
        844 if width < 600 else 800,
        color_scheme=scheme,
        api=MockApi(qsar=flag, qsar_fetch=fetch),
        **kw,
    )
    install_qsar(pg, qsar or QsarMockApi())
    pg.dialogs = []
    pg.on("dialog", lambda d: (pg.dialogs.append(d.message), d.dismiss()))
    pg.goto(pg.base + "/" + url)
    if wait:
        pg.wait_for_selector("#qsar-frame:not([hidden]), #qsar-unavailable")
        pg.wait_for_load_state("networkidle")
    return pg


def _file(pg, text=CSV, name="data.csv"):
    pg.set_input_files("#csv-file", {"name": name, "mimeType": "text/csv", "buffer": text.encode()})
    pg.wait_for_function("!document.getElementById('smiles-col').disabled")


def _create(pg, **kw):
    _file(pg, **kw)
    pg.click("#create")
    pg.wait_for_selector("#job-status")


def _done(pg, **kw):
    _create(pg, **kw)
    pg.wait_for_selector("#metrics-table, #job-failed", timeout=15000)


# ---------------- availability and nav ----------------
def test_nav_hides_qsar_when_the_flag_is_off(make_page):
    pg = _page(make_page, flag=False, url="app.html", wait=False)
    pg.wait_for_selector("nav.nav a")
    pg.wait_for_load_state("networkidle")
    assert "QSAR" not in pg.inner_text("nav.nav")
    assert any(c[1] == "/config" for c in pg.api.calls)


def test_nav_shows_qsar_when_the_flag_is_on_and_marks_the_current_page(make_page):
    pg = _page(make_page, url="app.html", wait=False)
    pg.wait_for_selector("nav.nav a[href='qsar.html']")
    pg.click("nav.nav a[href='qsar.html']")
    pg.wait_for_selector("#qsar-frame:not([hidden])")
    pg.wait_for_selector("nav.nav a[href='qsar.html'][aria-current=page]")


def test_nav_fails_closed_when_config_errors(make_page):
    pg = make_page(1280, 800, api=MockApi(qsar=True))
    pg.api.overrides[("GET", "^/config$")] = (500, {"detail": "boom"}, {})
    pg.goto(pg.base + "/app.html")
    pg.wait_for_selector("nav.nav a")
    pg.wait_for_load_state("networkidle")
    assert "QSAR" not in pg.inner_text("nav.nav")


def test_page_says_not_available_when_the_flag_is_off(make_page):
    pg = _page(make_page, flag=False)
    assert "not available in this preview" in pg.inner_text("#qsar-unavailable")
    assert pg.is_hidden("#qsar-frame")
    assert not pg.qsar.calls


def test_page_says_not_available_when_the_api_answers_404(make_page):
    pg = make_page(1280, 800, api=MockApi(qsar=True))  # no /qsar routes: the shared mock answers 404
    pg.goto(pg.base + "/qsar.html")
    pg.wait_for_selector("#qsar-unavailable")
    assert "not available in this preview" in pg.inner_text("#qsar-unavailable") and pg.is_hidden(
        "#qsar-frame"
    )


def test_shared_footer_has_legal_links_and_no_beta_marker(make_page):
    pg = _page(make_page)
    assert pg.is_visible("[data-testid=legal-links]") and pg.locator("[data-testid=beta-notice]").count() == 0
    assert pg.locator("[data-testid=prediction-notice]").count() == 0


# ---------------- form ----------------
def test_form_validation_blocks_submit_and_moves_focus(make_page):
    pg = _page(make_page)
    pg.click("#create")
    assert pg.get_attribute("#csv-file", "aria-invalid") == "true"
    assert pg.evaluate("document.activeElement.id") == "csv-file"
    assert (
        "Choose a CSV" in pg.inner_text("#qsar-form-csv_file-error")
        if pg.query_selector("#qsar-form-csv_file-error")
        else True
    )
    assert not [c for c in pg.qsar.calls if c[0] == "POST"]
    _file(pg, "smiles,v\nCCO,1\nCCC,2\n")
    pg.click("#create")
    assert "at least" in pg.inner_text("#qsar-form-csv_file-error")
    _file(pg)
    pg.select_option("#value-col", "smiles")
    pg.click("#create")
    assert (
        pg.get_attribute("#value-col", "aria-invalid") == "true"
        and pg.evaluate("document.activeElement.id") == "value-col"
    )
    assert "differ" in pg.inner_text("#qsar-form-value_col-error")
    assert pg.get_attribute("#value-col", "aria-describedby")
    assert not [c for c in pg.qsar.calls if c[0] == "POST"]


def test_columns_come_from_the_header_and_nothing_is_sent_until_submit(make_page):
    pg = _page(make_page)
    _file(pg)
    assert pg.eval_on_selector_all("#smiles-col option", "o => o.map(x => x.textContent)") == [
        "Choose a column",
        "smiles",
        "ic50_nM",
        "name",
    ]
    assert pg.input_value("#smiles-col") == "smiles" and pg.input_value("#value-col") == "ic50_nM"
    assert not [c for c in pg.qsar.calls if c[0] == "POST"]
    assert "3 columns" in pg.inner_text("#csv-info")


def test_chembl_option_only_when_fetch_allowed(make_page):
    pg = _page(make_page)
    assert pg.is_hidden("#chembl-opt")
    pg2 = _page(make_page, fetch=True)
    assert pg2.is_visible("#chembl-opt")
    pg2.check("#src-chembl")
    assert pg2.is_visible("#chembl-target") and pg2.is_hidden("#csv-file")
    pg2.click("#create")
    assert pg2.get_attribute("#chembl-target", "aria-invalid") == "true"
    pg2.fill("#chembl-target", "CHEMBL203")
    pg2.click("#create")
    pg2.wait_for_selector("#metrics-table", timeout=15000)
    body = [c[2] for c in pg2.qsar.calls if c[0] == "POST"][0]
    assert (
        body["source"] == "chembl"
        and body["chembl_target"] == "CHEMBL203"
        and body["activity_type"] == "IC50"
        and "csv_b64" not in body
    )


def test_fetch_disabled_is_handled_gracefully(make_page):
    pg = _page(
        make_page,
        fetch=True,
        qsar=QsarMockApi(create_error=(403, "fetch_disabled", "Fetching from ChEMBL is off.")),
    )
    pg.check("#src-chembl")
    pg.fill("#chembl-target", "CHEMBL203")
    pg.click("#create")
    pg.wait_for_function("document.getElementById('form-error').textContent.length > 0")
    assert (
        "Fetch failed" in pg.inner_text("#form-error")
        and pg.is_hidden("#chembl-opt")
        and pg.is_checked("#src-csv")
    )
    assert pg.errors == [] or all("403" in e for e in pg.errors)


@pytest.mark.parametrize(
    "err,field",
    [
        ((400, "bad_target", "No such target."), "chembl-target"),
        ((400, "bad_csv", "Could not read the CSV."), "csv-file"),
        ((413, "too_large", "Too many rows."), "csv-file"),
    ],
)
def test_server_errors_land_on_the_field(make_page, err, field):
    pg = _page(make_page, fetch=True, qsar=QsarMockApi(create_error=err))
    if field == "chembl-target":
        pg.check("#src-chembl")
        pg.fill("#chembl-target", "CHEMBL1")
        pg.click("#create")
    else:
        _file(pg)
        pg.click("#create")
    pg.wait_for_function(f"document.getElementById('{field}').getAttribute('aria-invalid') === 'true'")
    assert pg.evaluate("document.activeElement.id") == field and err[2] in pg.inner_text("form#qsar-form")


@pytest.mark.parametrize("code", ["quota", "busy"])
def test_quota_and_busy_show_the_servers_message(make_page, code):
    pg = _page(
        make_page,
        qsar=QsarMockApi(create_error=(429 if code == "quota" else 503, code, f"Message for {code}.")),
    )
    _file(pg)
    pg.click("#create")
    pg.wait_for_function("document.getElementById('form-error').textContent.length > 0")
    assert (
        f"Message for {code}." in pg.inner_text("#form-error")
        and pg.get_attribute("#form-error", "role") == "alert"
    )
    assert pg.is_enabled("#create")


# ---------------- jobs, polling, results ----------------
def test_create_job_polls_to_done_and_shows_the_result(make_page):
    pg = _page(make_page)
    _done(pg)
    body = [c[2] for c in pg.qsar.calls if c[0] == "POST" and c[1] == "/qsar/jobs"][0]
    assert (
        body["source"] == "csv"
        and body["smiles_col"] == "smiles"
        and body["value_col"] == "ic50_nM"
        and body["value_unit"] == "nM"
    )
    assert body["log_transform"] is True and body["preset"] == "standard" and body["split"] == "scaffold"
    assert base64.b64decode(body["csv_b64"]).decode() == CSV and "chembl_target" not in body
    txt = pg.inner_text("#job-result")
    for want in (
        "0.610",
        "0.950",
        "83%",
        "0.35",
        "96",
        "24",
        "Invalid SMILES",
        "Duplicates merged",
        "Test compounds, below 30: 24",
    ):
        assert want in txt, want
    assert (
        pg.locator("#job-result img, #job-result figure, #job-result figcaption, #job-result caption").count()
        == 0
    )
    assert pg.get_attribute("#job-status", "aria-live") == "polite"
    assert pg.get_attribute("#report-link", "href").endswith("/report.md")
    assert pg.locator("tr[data-job]").count() == 1
    assert (
        pg.get_attribute("#metrics-table", "data-beats") == "true"
        and pg.locator("[data-testid=no-beat]").count() == 0
    )
    assert [c for c in pg.qsar.calls if c[0] == "GET" and c[1].endswith("/data")]
    assert not [c for c in pg.qsar.calls if "/figure/" in c[1]]


def test_polling_announces_state_changes_backs_off_and_stops(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("queued", "queued", "running", "done")))
    pg.evaluate(
        "window.__lines = []; new MutationObserver(() => window.__lines.push(document.getElementById('job-status').textContent)).observe(document.getElementById('job-status'), {childList: true, characterData: true, subtree: true})"
    )
    _done(pg)
    lines = [x for x in pg.evaluate("window.__lines") if x.startswith("State")]
    assert lines[0].startswith("State: queued") and any("running, fitting" in x for x in lines)
    assert len(lines) == len(set(lines))  # an unchanged state is not announced again
    n = len([c for c in pg.qsar.calls if c[0] == "GET" and c[1].startswith("/qsar/jobs/q")])
    pg.wait_for_timeout(2500)
    assert (
        len([c for c in pg.qsar.calls if c[0] == "GET" and c[1].startswith("/qsar/jobs/q")]) == n
    )  # stopped on the terminal state


def test_failed_job_shows_the_error_as_an_alert(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("running", "failed"), fail=True))
    _done(pg)
    assert pg.get_attribute("#job-failed", "role") == "alert"
    assert (
        "failed" in pg.inner_text("#job-failed")
        and "No valid structures" in pg.inner_text("#job-failed")
        and "bad_csv" in pg.inner_text("#job-failed")
    )
    assert pg.is_hidden("#predict-panel")


def test_not_beating_the_baseline_is_one_numeric_row_and_predictions_are_off(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",), beats=False))
    _done(pg)
    assert pg.inner_text("[data-testid=no-beat]") == "Model RMSE 0.980 >= baseline RMSE 0.970"
    assert pg.get_attribute("#metrics-table", "data-beats") == "false"
    assert pg.is_disabled("#predict-btn") and pg.is_disabled("#smiles-in")
    assert pg.inner_text("#predict-msg") == "Predictions disabled"
    assert "NOT" not in pg.inner_text("#job-result")


def test_the_result_view_has_no_verdict_block_and_no_prose(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _done(pg)
    low = pg.inner_text("#job-result").lower()
    for phrase in (
        "compared with the baseline",
        "one split",
        "says nothing",
        "does not beat",
        "applicability domain",
        "unreliable",
        "should not be used",
    ):
        assert phrase not in low, phrase
    assert pg.locator("[data-testid=verdict]").count() == 0
    assert [
        t
        for t in pg.locator("#job-result p").all_inner_texts()
        if t.count(" ") > 6 and not t.startswith("Download")
    ] == []


@pytest.mark.parametrize("beats", [True, False])
def test_chembl_attribution_is_always_shown_when_set(make_page, beats):
    attr = "Data from ChEMBL (CC BY-SA 3.0), version 34."
    pg = _page(make_page, qsar=QsarMockApi(script=("done",), beats=beats, attribution=attr))
    _done(pg)
    assert pg.inner_text("[data-testid=attribution]") == attr and pg.is_visible("[data-testid=attribution]")


def test_a_missing_data_file_shows_an_error_and_keeps_the_metrics(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",), data=None))
    _done(pg)
    pg.wait_for_selector("#qr-charts [data-state=error]")
    assert pg.is_visible("#metrics-table") and pg.locator("[data-testid=qr-parity]").count() == 0


def test_no_attribution_line_when_null(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _done(pg)
    assert pg.locator("[data-testid=attribution]").count() == 0


def test_open_a_job_from_the_list_and_deep_link(make_page):
    pg = _page(make_page, qsar=QsarMockApi(seed=(SEEDED,)), url=f"qsar.html?job={SEEDED}")
    pg.wait_for_selector("#metrics-table")
    pg.goto(pg.base + "/qsar.html")
    pg.wait_for_selector("tr[data-job] a")
    assert pg.is_hidden("#detail-panel")
    pg.click("tr[data-job] a")
    pg.wait_for_selector("#metrics-table")
    assert pg.evaluate("document.activeElement.id") == "detail-h"


# ---------------- predictions ----------------
def test_predictions_mark_outside_domain_rows_and_never_hide_them(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _done(pg)
    far = "CCCCCCCCCCCCCCCCCCCCCCCCCC"
    pg.fill("#smiles-in", f"CCO\n{far}\n")
    pg.click("#predict-btn")
    pg.wait_for_selector("#pred-table")
    rows = pg.locator("#pred-table tbody tr")
    assert rows.count() == 2
    assert (
        rows.nth(0).get_attribute("data-domain") == "in" and rows.nth(1).get_attribute("data-domain") == "out"
    )
    assert "In domain" in rows.nth(0).inner_text() and "0.71" in rows.nth(0).inner_text()
    out = rows.nth(1).inner_text()
    assert (
        "Outside domain" in out
        and "0.12" in out
        and "6.10" in out
        and "5.20 to 7.00" in out
        and "unreliable" not in out
    )
    assert pg.locator("#pred-table caption, #ood-summary").count() == 0
    assert pg.inner_text("#predict-msg") == "Predicted 2, outside domain 1"
    assert pg.evaluate("document.activeElement.id") == "predict-res-h"
    assert pg.evaluate(
        "getComputedStyle(document.querySelector('tr.ood td')).backgroundColor"
    ) != pg.evaluate("getComputedStyle(document.querySelector('tr[data-domain=in] td')).backgroundColor")
    sent = [c[2] for c in pg.qsar.calls if c[1].endswith("/predict")][0]
    assert sent == {"smiles": ["CCO", far]}


def test_predict_limits_and_empty_input(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _done(pg)
    pg.click("#predict-btn")
    assert (
        pg.get_attribute("#smiles-in", "aria-invalid") == "true"
        and pg.evaluate("document.activeElement.id") == "smiles-in"
    )
    pg.fill("#smiles-in", "\n".join(["CCO"] * 51))
    pg.click("#predict-btn")
    assert "at most 50" in pg.inner_text("#predict-form") and not [
        c for c in pg.qsar.calls if c[1].endswith("/predict")
    ]
    pg.fill("#smiles-in", "\n".join(["CCO"] * 50))
    pg.click("#predict-btn")
    pg.wait_for_selector("#pred-table")
    assert pg.locator("#pred-table tbody tr").count() == 50


# ---------------- delete ----------------
def test_delete_needs_an_in_page_confirmation(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _done(pg)
    pg.click("#delete-job")
    pg.wait_for_selector("dialog[open]")
    assert "cannot be undone" in pg.inner_text("dialog")
    pg.click("#cd-cancel")
    assert (
        not [c for c in pg.qsar.calls if c[0] == "DELETE"]
        and pg.evaluate("document.activeElement.id") == "delete-job"
    )
    pg.click("#delete-job")
    pg.click("#cd-ok")
    pg.wait_for_selector("#detail-panel", state="hidden")
    assert [c for c in pg.qsar.calls if c[0] == "DELETE"]
    pg.wait_for_function("document.getElementById('jobs').textContent.includes('No jobs')")
    assert "deleted" in pg.inner_text("#form-msg") and pg.evaluate("document.activeElement.id") == "jobs-h"
    assert pg.dialogs == []  # no alert() or confirm()


# ---------------- a11y, layout, CSP ----------------
def _clean(pg):
    assert axe_audit(pg) == []
    assert audit(pg) == []
    assert [e for e in pg.errors if not any(n in e for n in NOISE)] == []


def _predicted(pg):
    _done(pg)
    pg.fill("#smiles-in", "CCO\nCCCCCCCCCCCCCCCCCCCCCCCCCC")
    pg.click("#predict-btn")
    pg.wait_for_selector("#pred-table")


STATES = {
    "empty": lambda pg: None,
    "errors": lambda pg: pg.click("#create"),
    "done": _done,
    "predicted": _predicted,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("state", list(STATES))
def test_qsar_has_no_axe_or_inhouse_violations(make_page, state, width, scheme):
    pg = _page(
        make_page,
        width,
        scheme,
        qsar=QsarMockApi(script=("done",), attribution="Data from ChEMBL (CC BY-SA 3.0)."),
        fetch=True,
    )
    STATES[state](pg)
    _clean(pg)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_qsar_failed_baseline_and_unavailable_states_are_clean(make_page, scheme):
    pg = _page(make_page, 1280, scheme, qsar=QsarMockApi(script=("done",), fail=True))
    _done(pg)
    _clean(pg)
    pg2 = _page(make_page, 1280, scheme, qsar=QsarMockApi(script=("done",), beats=False))
    _done(pg2)
    _clean(pg2)
    pg3 = _page(make_page, 1280, scheme, flag=False)
    _clean(pg3)


@pytest.mark.parametrize("state", list(STATES))
def test_qsar_no_horizontal_scroll_at_390px(make_page, state):
    pg = _page(
        make_page, 390, qsar=QsarMockApi(script=("done",), attribution="Data from ChEMBL (CC BY-SA 3.0).")
    )
    STATES[state](pg)
    assert (
        pg.evaluate("document.documentElement.scrollWidth") <= 390
        and pg.evaluate("document.body.scrollWidth") <= 390
    )


def test_qsar_keyboard_only_flow(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _file(pg)
    pg.focus("#create")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#metrics-table")
    pg.focus("#smiles-in")
    pg.keyboard.type("CCO")
    pg.keyboard.press("Tab")
    assert pg.evaluate("document.activeElement.id") == "predict-btn"
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#pred-table")
    assert pg.evaluate(
        "[...document.querySelectorAll('[tabindex]')].every(e => Number(e.getAttribute('tabindex')) <= 0)"
    )


def test_qsar_landmarks_headings_and_names(make_page):
    pg = _page(make_page, qsar=QsarMockApi(script=("done",)))
    _predicted(pg)
    assert (
        pg.title().strip()
        and pg.evaluate("document.querySelectorAll('main').length") == 1
        and pg.evaluate("document.querySelectorAll('h1').length") == 1
    )
    levels = pg.evaluate("[...document.querySelectorAll('h1,h2,h3,h4')].map(h => Number(h.tagName[1]))")
    assert all(b - a <= 1 for a, b in zip(levels, levels[1:], strict=False)), levels
    for i in ("job-status", "form-msg", "predict-msg", "csv-info"):
        assert (
            pg.get_attribute(f"#{i}", "role") == "status"
            and pg.get_attribute(f"#{i}", "aria-live") == "polite"
        ), i
    assert pg.get_attribute("#form-error", "role") == "alert"


def test_qsar_runs_under_the_real_csp_with_no_violations(make_hpage):
    pg = make_hpage(1280, 800, api=MockApi(qsar=True, qsar_fetch=True))
    install_qsar(pg, QsarMockApi(script=("done",), attribution="Data from ChEMBL (CC BY-SA 3.0)."))
    pg.goto(pg.base + "/qsar.html")
    pg.wait_for_selector("#qsar-frame:not([hidden])")
    _create(pg)
    pg.wait_for_selector("#metrics-table")
    pg.fill("#smiles-in", "CCO")
    pg.click("#predict-btn")
    pg.wait_for_selector("#pred-table")
    assert [e for e in pg.errors if not any(n in e for n in NOISE)] == []
