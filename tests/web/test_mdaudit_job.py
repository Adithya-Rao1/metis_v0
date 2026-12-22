"""The audit panel on a completed prepare job (web/js/mdprep.js mounts web/js/mdaudit.js against the job id) on the mock API."""

import pytest
from a11y import audit, axe_audit
from mockapi import AuditMock
from test_mdaudit import GAP, Mock, _open
from test_mdprep_a11y import JOB, _inspected, _prepared

PANEL = "#job-audit"


def _job_audited(make, mock=None, **kw):
    pg = _open(make, Mock(mock) if mock else None, **kw)
    _prepared(pg)
    pg.click("#job-audit-run")
    pg.wait_for_selector(f"{PANEL} .au-card")
    return pg


def _card(pg, fid):
    return pg.locator(f'{PANEL} .au-card[data-fault="{fid}"]')


def _decisions(pg):
    return [c for c in pg.md.audit.calls if c[0] == "POST" and c[1].endswith("/decisions")]


def test_audit_button_is_on_the_completed_job_and_nothing_runs_before_it(make_page):
    pg = _open(make_page)
    _prepared(pg)
    assert pg.is_enabled("#job-audit-run") and pg.inner_text("#job-audit-run") == "Audit"
    assert pg.is_hidden(PANEL) and pg.md.audit.calls == []


def test_panel_renders_strip_cards_and_counts_against_the_job_id(make_page):
    pg = _job_audited(make_page)
    assert pg.md.audit.calls == [("POST", f"/mdprep/jobs/{JOB}/audit", {"ph": 7.0})]
    assert pg.locator(f"{PANEL} .au-card").count() == 8
    assert pg.locator(f"{PANEL} .au-strip").count() == 2
    assert pg.locator(f"{PANEL} .au-tile:has(dt:text-is('Checks')) dd").inner_text() == "21/21"


def test_a_decision_persists_to_the_job_id(make_page):
    pg = _job_audited(make_page)
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    pg.wait_for_function("document.querySelector('#job-audit .au-decided').textContent === 'Decided 1/7'")
    assert _decisions(pg)[-1][1:] == (f"/mdprep/jobs/{JOB}/audit/decisions", {"decisions": {GAP: "cap"}})
    assert _card(pg, GAP).locator("input:checked").get_attribute("value") == "cap"


def test_the_job_panel_is_independent_of_the_pre_build_panel(make_page):
    pg = _open(make_page)
    _inspected(pg)
    pg.click("#audit-run")
    pg.wait_for_selector("#audit .au-card")
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    pg.click("#job-audit-run")
    pg.wait_for_selector(f"{PANEL} .au-card")
    assert pg.locator("#audit .au-card").count() == pg.locator(f"{PANEL} .au-card").count() == 8
    assert pg.evaluate(
        "document.querySelectorAll('[id]').length === new Set([...document.querySelectorAll('[id]')].map(e => e.id)).size"
    )


def test_other_actions_stay_enabled_and_the_job_panel_has_no_locate_button(make_page):
    pg = _job_audited(make_page)
    assert all(pg.is_enabled(s) for s in ("#prep", "#dl-bundle", "#delete-prep"))
    assert pg.locator(f"{PANEL} .au-card .btn").count() == 0


def test_the_job_panel_has_no_captions_and_no_sentences(make_page):
    pg = _job_audited(make_page)
    assert pg.locator(f"{PANEL} figcaption, {PANEL} .caption").count() == 0
    longest = pg.evaluate(
        "Math.max(0, ...[...document.querySelectorAll('#job-audit p, #job-audit .au-msg, #job-audit h3, #job-audit h4, #job-audit dt, #job-audit li')]"
        ".map(e => e.textContent.trim().split(/\\s+/).filter(Boolean).length))"
    )
    assert longest <= 3


def test_a_failed_save_shows_the_error_in_the_job_panel(make_page):
    mock = AuditMock()
    pg = _job_audited(make_page, mock)
    mock.fail = True
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    pg.wait_for_function("document.querySelector('#job-audit .au-msg').textContent.length > 0")
    assert _card(pg, GAP).locator("input:checked").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 375])
def test_job_panel_has_no_axe_violations_and_does_not_scroll_the_page(make_page, width, scheme):
    pg = _job_audited(make_page, width=width, scheme=scheme)
    assert audit(pg) == []
    found = axe_audit(pg)
    assert not found, found
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
