"""QSAR result charts (web/js/qsarcharts.js, qsarresult.js) on the mock API: parity scatter, model comparison, domain filter, hover and
keyboard access, hostile SMILES, axe in both themes, phone width, the real CSP."""

import pytest
from a11y import audit, axe_audit
from mockapi import MockApi, QsarMockApi, install_qsar, qsar_data
from test_qsar import NOISE, _create, _done, _page

N = 24


def _charts(make_page, width=1280, scheme="light", **kw):
    pg = _page(make_page, width, scheme, qsar=QsarMockApi(script=("done",), **kw))
    _done(pg)
    pg.wait_for_selector("[data-testid=qr-parity]")
    return pg


def _pts(pg, cls=""):
    return pg.locator(f"[data-testid=qr-parity] .qr-pt{cls}")


def test_the_result_view_has_charts_and_no_images(make_page):
    pg = _charts(make_page)
    assert _pts(pg).count() == N and pg.locator("[data-testid=qr-models] .qr-row").count() == 3
    assert pg.locator("#job-result img, #job-result figure, #job-result canvas").count() == 0
    assert (
        pg.locator("[data-testid=qr-parity] .qr-diag").count() == 1
        and pg.locator("[data-testid=qr-parity] .qr-bar").count() == N
    )
    assert [c for c in pg.qsar.calls if c[1].endswith("/data")] and not [
        c for c in pg.qsar.calls if "/figure/" in c[1]
    ]
    assert pg.inner_text("[data-testid=qr-count]") == f"n = {N}/{N}"


def test_the_domain_filter_shows_only_the_chosen_points(make_page):
    pg = _charts(make_page)
    pg.select_option("#qr-domain", "in")
    assert _pts(pg).count() == 18 and _pts(pg, "[data-domain=out]").count() == 0
    assert pg.inner_text("[data-testid=qr-count]") == f"n = 18/{N}"
    pg.select_option("#qr-domain", "out")
    assert _pts(pg).count() == 6 and _pts(pg, "[data-domain=in]").count() == 0
    pg.select_option("#qr-domain", "all")
    assert _pts(pg).count() == N


def test_hover_shows_the_point_details_as_text(make_page):
    pg = _charts(make_page)
    pt = _pts(pg).first
    assert pg.is_hidden(".qr-tip")
    pt.hover()
    tip = pg.inner_text("#qr-parity-panel .qr-tip")
    first = qsar_data()["test"][0]
    for want in (
        first["smiles"],
        f"Measured: {first['y']:.2f}",
        f"Predicted: {first['pred']:.2f}",
        "Interval:",
        "Domain: In domain",
        "Similarity:",
    ):
        assert want in tip, want
    pg.mouse.move(2, 2)
    assert pg.is_hidden("#qr-parity-panel .qr-tip")
    _pts(pg, "[data-domain=out]").first.hover()
    assert "Domain: Outside domain" in pg.inner_text("#qr-parity-panel .qr-tip")


def test_points_are_keyboard_reachable_with_one_tab_stop(make_page):
    pg = _charts(make_page)
    assert (
        pg.evaluate("document.querySelectorAll('[data-testid=qr-parity] .qr-pt[tabindex=\"0\"]').length") == 1
    )
    pg.focus("[data-testid=qr-parity] .qr-pt[tabindex='0']")
    assert pg.is_visible("#qr-parity-panel .qr-tip")
    start = pg.evaluate("[...document.querySelectorAll('.qr-pt')].indexOf(document.activeElement)")
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowUp")
    moved = pg.evaluate("[...document.querySelectorAll('.qr-pt')].indexOf(document.activeElement)")
    assert moved >= 0 and moved != start
    assert (
        pg.evaluate("document.querySelectorAll('[data-testid=qr-parity] .qr-pt[tabindex=\"0\"]').length") == 1
    )
    pg.keyboard.press("Escape")
    assert pg.is_hidden("#qr-parity-panel .qr-tip")
    assert all(pg.get_attribute(f"[data-testid=qr-parity] .qr-pt >> nth={i}", "aria-label") for i in range(3))


def test_model_comparison_marks_the_selected_candidate_and_lists_both_scores(make_page):
    pg = _charts(make_page)
    rows = pg.locator("[data-testid=qr-models] .qr-row")
    assert [rows.nth(i).get_attribute("data-model") for i in range(3)] == ["mean", "ridge", "rf"]
    assert [rows.nth(i).get_attribute("data-selected") for i in range(3)] == ["false", "false", "true"]
    assert (
        pg.locator("[data-testid=qr-models] .qr-cv").count() == 3
        and pg.locator("[data-testid=qr-models] .qr-test").count() == 3
    )
    assert "0.68" in rows.nth(2).text_content() and "0.61" in rows.nth(2).text_content()
    assert "selected" in rows.nth(2).get_attribute("aria-label") and "selected" not in rows.nth(
        0
    ).get_attribute("aria-label")
    rows.nth(2).focus()
    assert "Selected: yes" in pg.inner_text("#qr-models-panel .qr-tip")


def test_without_intervals_or_domain_the_chart_drops_those_controls(make_page):
    pg = _charts(make_page, data=qsar_data(intervals=False, domain=False))
    assert _pts(pg).count() == N and pg.locator("[data-testid=qr-parity] .qr-bar").count() == 0
    assert pg.locator("#qr-domain").count() == 0 and _pts(pg, ".na").count() == N
    assert "Interval" not in pg.inner_text("#qr-parity-panel .qr-key")


def test_hostile_smiles_stay_text(make_page):
    data = qsar_data()
    data["test"][0]["smiles"] = "<img src=x onerror=window.__pwned=1>"
    pg = _charts(make_page, data=data)
    _pts(pg).first.hover()
    assert "<img src=x" in pg.inner_text("#qr-parity-panel .qr-tip")
    assert pg.evaluate("window.__pwned") is None and pg.locator("#qr-parity-panel img").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 375])
def test_charts_have_no_axe_or_inhouse_violations(make_page, width, scheme):
    pg = _charts(make_page, width, scheme)
    _pts(pg).first.hover()
    assert axe_audit(pg) == [] and audit(pg) == []
    assert [e for e in pg.errors if not any(n in e for n in NOISE)] == []


def test_no_horizontal_scroll_at_375px(make_page):
    pg = _charts(make_page, 375)
    assert (
        pg.evaluate("document.documentElement.scrollWidth") <= 375
        and pg.evaluate("document.body.scrollWidth") <= 375
    )
    box = pg.locator("[data-testid=qr-parity]").bounding_box()
    assert box["width"] <= 375


def test_charts_run_under_the_real_csp_with_no_violations(make_hpage):
    pg = make_hpage(1280, 800, api=MockApi(qsar=True))
    install_qsar(pg, QsarMockApi(script=("done",)))
    pg.goto(pg.base + "/qsar.html")
    pg.wait_for_selector("#qsar-frame:not([hidden])")
    _create(pg)
    pg.wait_for_selector("[data-testid=qr-parity] .qr-pt")
    _pts(pg).first.hover()
    pg.select_option("#qr-domain", "out")
    assert [e for e in pg.errors if not any(n in e for n in NOISE)] == []
