"""MD structure audit panel (web/js/mdaudit.js, mdauditcards.js, mdauditcharts.js) on the mock API: optional audit that never blocks Prepare,
residue strips, fault cards, decisions, a11y in both themes at two widths, the real CSP."""

import json
import re

import pytest
from a11y import audit, axe_audit
from mockapi import AuditMock, MockApi, install
from test_mdprep_a11y import JOB, MdPrepMock, _inspected

GAP = "chain_gap:A:120"
STRIP = "#audit .au-strip"


class Mock(MdPrepMock):
    def __init__(self, audit_mock=None):
        super().__init__()
        self.audit = audit_mock or AuditMock()

    def respond(self, route):
        path = route.request.url.split("?")[0]
        if f"/mdprep/jobs/{JOB}/audit" in path:
            return self.audit.respond(route)
        if path.endswith(f"/mdprep/jobs/{JOB}/structure"):
            self.calls.append(("GET", path.split("/api")[-1]))
            return route.fulfill(status=200, body=json.dumps({"format": "pdb", "text": "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00  0.00           N\n"}), headers={"content-type": "application/json"})
        return super().respond(route)


def _open(make, mock=None, width=1280, scheme="light"):
    pg = make(width, 844 if width < 600 else 800, color_scheme=scheme, api=None)
    install(pg, MockApi())
    pg.md = mock or Mock()
    pg.route("**/api/mdprep/**", pg.md.respond)
    pg.goto(pg.base + "/mdprep.html")
    pg.wait_for_selector("#md-frame:not([hidden])")
    pg.wait_for_load_state("networkidle")
    return pg


def _audited(make, mock=None, **kw):
    pg = _open(make, mock, **kw)
    _inspected(pg)
    pg.click("#audit-run")
    pg.wait_for_selector("#audit .au-card")
    pg.wait_for_function("(() => { const c = document.querySelector('#audit-view .au-3d'); return c && (c.dataset.shown === '1' || c.dataset.webgl === 'off'); })()")
    return pg


def _cell(pg, chain, n):
    return pg.locator(f'{STRIP}[data-chain="{chain}"] .au-c[data-n="{n}"]')


def _card(pg, fid):
    return pg.locator(f'#audit .au-card[data-fault="{fid}"]')


def _tile(pg, label):
    return pg.locator(f'#audit .au-tile:has(dt:text-is("{label}")) dd')


def _posts(pg):
    return [c for c in pg.md.audit.calls if c[0] == "POST"]


def test_audit_button_runs_the_audit_and_nothing_runs_before_it(make_page):
    pg = _open(make_page)
    assert pg.is_disabled("#audit-run") and pg.is_hidden("#audit")
    _inspected(pg)
    assert pg.is_enabled("#audit-run") and pg.is_hidden("#audit") and pg.md.audit.calls == []
    pg.click("#audit-run")
    pg.wait_for_selector("#audit .au-card")
    assert pg.md.audit.calls == [("POST", f"/mdprep/jobs/{JOB}/audit", {"ph": 7.0})]
    assert pg.locator(".au-stale").count() == 0
    assert pg.is_visible("#audit")


def test_prepare_is_enabled_before_during_and_after_the_audit(make_page):
    pg = _open(make_page)
    _inspected(pg)
    assert pg.is_enabled("#prep")
    pg.click("#audit-run")
    pg.wait_for_selector("#audit .au-card")
    assert _tile(pg, "Unreviewed").inner_text() == "7" and _tile(pg, "Blockers").inner_text() == "3"
    assert pg.is_enabled("#prep")
    pg.click("#audit .au-ack-all")
    pg.wait_for_function("document.querySelector('.au-tile:nth-child(4) dd').textContent === '3'")
    assert pg.is_enabled("#prep")
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    pg.wait_for_selector("#prep:not([disabled])")
    assert pg.locator("#prep-why").count() == 0


def test_strips_have_one_cell_per_residue_slot_with_their_states(make_page):
    pg = _audited(make_page)
    assert _cell(pg, "A", 1).count() == 1 and pg.locator(f'{STRIP}[data-chain="A"] .au-c').count() == 300
    assert pg.locator(f'{STRIP}[data-chain="B"] .au-c').count() == 40
    count = lambda st: pg.locator(f"{STRIP} .au-c.{st}").count()
    assert (count("missing"), count("altloc"), count("clash"), count("partial_occupancy"), count("nonstandard")) == (10, 2, 2, 1, 1)
    assert pg.locator(f"{STRIP} .au-lig").count() == 10
    ticks = pg.locator(f'{STRIP}[data-chain="A"] text').all_text_contents()
    assert ticks[:3] == ["10", "20", "30"] and len(ticks) == 30
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert pg.evaluate("(() => { const s = document.querySelector('.au-scroll'); return s.scrollWidth > s.clientWidth; })()")


def test_hover_shows_the_residue_and_its_state_as_text(make_page):
    pg = _audited(make_page)
    assert pg.is_hidden(f"{STRIP} .au-tip >> nth=0")
    _cell(pg, "A", 88).hover()
    tip = pg.locator(f'{STRIP}[data-chain="A"] .au-tip')
    assert re.fullmatch(r"[A-Z]{3} 88\nNonstandard", tip.inner_text()) and tip.get_attribute("role") == "tooltip"
    _cell(pg, "A", 50).hover()
    assert "Resolved" in tip.inner_text()


def test_arrow_keys_move_between_residues_and_enter_selects_the_fault(make_page):
    pg = _audited(make_page)
    active = "document.activeElement.dataset.n"
    _cell(pg, "A", 1).focus()
    pg.keyboard.press("ArrowRight")
    assert pg.evaluate(active) == "2"
    pg.keyboard.press("End")
    assert pg.evaluate(active) == "300"
    pg.keyboard.press("PageUp")
    assert pg.evaluate(active) == "290"
    pg.keyboard.press("Home")
    assert pg.evaluate(active) == "1"
    assert pg.locator(f'{STRIP}[data-chain="A"] .au-c[tabindex="0"]').count() == 1
    _cell(pg, "A", 121).focus()
    pg.keyboard.press("Enter")
    assert _card(pg, GAP).get_attribute("data-selected") == "true"
    assert pg.locator(f'{STRIP}[data-chain="A"] .au-c.sel').count() == 8


def test_clicking_a_card_highlights_its_residues_in_the_strip(make_page):
    pg = _audited(make_page)
    _card(pg, "altloc:A:210").locator("h4").click()
    assert pg.locator(f"{STRIP} .au-c.sel").count() == 2
    assert _cell(pg, "A", 211).get_attribute("class").split() == ["au-c", "altloc", "sel"]


def test_cards_are_grouped_by_severity_with_labels_metrics_and_chips(make_page):
    pg = _audited(make_page)
    groups = pg.locator("#audit .au-group")
    assert groups.evaluate_all("g => g.map(x => x.dataset.severity)") == ["blocker", "warning", "info"]
    assert [groups.nth(i).locator(".au-card").count() for i in range(3)] == [3, 4, 1]
    titles = pg.locator("#audit .au-card h4").all_inner_texts()
    assert titles[:3] == ["Chain gap", "Metal site", "Missing parameters"] and "Alternate locations" in titles
    gap = _card(pg, GAP)
    assert gap.locator(".au-m").all_inner_texts() == ["Gap length\n8", "Ligand distance\n6.4 Å"]
    assert gap.locator(".au-chips li").all_inner_texts() == ["A 120-127"]
    assert _card(pg, "missing_atoms:A:45").locator(".au-chips li").all_inner_texts() == ["A 45-47", "A 50", "LYS"]
    assert _card(pg, "metal_site:A:201").locator('.au-chips li[data-kind="name"]').all_inner_texts() == ["ZN"]
    assert gap.locator('.au-chips li[data-kind="name"]').count() == 0
    assert _card(pg, "ligand_missing_params:None:C1").locator(".au-chips li").all_inner_texts() == ["C1", "N3"]
    assert _card(pg, "metal_site:A:201").locator(".au-m").first.inner_text() == "Metals\n1"
    assert gap.locator(".au-opt").all_inner_texts() == ["Cap", "Model loop", "Acknowledge"]


def test_header_shows_counts_and_the_decided_tag(make_page):
    pg = _audited(make_page)
    assert [_tile(pg, t).inner_text() for t in ("Blockers", "Warnings", "Info", "Unreviewed", "Checks")] == ["3", "4", "1", "7", "21/21"]
    assert pg.inner_text("#audit .au-decided") == "Decided 0/7"
    assert not re.search(r"\b(closed|open|lock)\b", pg.inner_text("#audit"), re.I)


def test_a_decision_is_saved_and_the_card_shows_the_choice(make_page):
    pg = _audited(make_page)
    assert _card(pg, GAP).get_attribute("data-decided") == "false" and _card(pg, GAP).locator("input:checked").count() == 0
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    pg.wait_for_function("document.querySelector('.au-decided').textContent === 'Decided 1/7'")
    assert _posts(pg)[-1][1:] == (f"/mdprep/jobs/{JOB}/audit/decisions", {"decisions": {GAP: "cap"}})
    assert _card(pg, GAP).locator("input:checked").get_attribute("value") == "cap" and _card(pg, GAP).get_attribute("data-decided") == "true"
    assert _tile(pg, "Unreviewed").inner_text() == "6"


def test_quick_changes_are_sent_together_and_the_last_choice_wins(make_page):
    pg = _audited(make_page)
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    _card(pg, GAP).locator('.au-opt[data-option="model_loop"]').click()
    _card(pg, "altloc:A:210").locator('.au-opt[data-option="keep_highest"]').click()
    pg.wait_for_function("document.querySelector('.au-decided').textContent === 'Decided 2/7'")
    decisions = [c for c in _posts(pg) if c[1].endswith("/decisions")]
    assert len(decisions) == 1 and decisions[0][2] == {"decisions": {GAP: "model_loop", "altloc:A:210": "keep_highest"}}


def test_acknowledge_all_warnings_leaves_blockers_alone(make_page):
    pg = _audited(make_page)
    pg.click("#audit .au-ack-all")
    pg.wait_for_function("document.querySelector('.au-decided').textContent === 'Decided 4/7'")
    sent = _posts(pg)[-1][2]["decisions"]
    assert len(sent) == 4 and set(sent.values()) == {"acknowledge"} and GAP not in sent
    assert pg.is_disabled("#audit .au-ack-all") and _card(pg, GAP).get_attribute("data-decided") == "false"


def test_a_failed_save_reverts_the_card_and_shows_the_error(make_page):
    mock = AuditMock()
    pg = _audited(make_page, Mock(mock))
    mock.fail = True
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    pg.wait_for_function("document.querySelector('.au-msg').textContent.length > 0")
    assert pg.get_attribute(".au-msg", "data-kind") == "error" and _card(pg, GAP).locator("input:checked").count() == 0


@pytest.mark.parametrize(("run", "kind"), [(19, "error"), (21, None)])
def test_checks_tile_uses_the_error_color_only_when_a_detector_did_not_run(make_page, run, kind):
    pg = _audited(make_page, Mock(AuditMock(checks_run=run)))
    err = pg.evaluate("(() => { const s = document.createElement('span'); s.style.color = 'var(--err)'; document.body.append(s); return getComputedStyle(s).color; })()")
    color = _tile(pg, "Checks").evaluate("e => getComputedStyle(e).color")
    assert _tile(pg, "Checks").inner_text() == f"{run}/21"
    assert (color == err) == (kind == "error")


def test_the_panel_has_no_captions_and_no_sentences(make_page):
    pg = _audited(make_page)
    assert pg.locator("#audit figcaption, #audit .caption").count() == 0
    longest = pg.evaluate("Math.max(0, ...[...document.querySelectorAll('#audit p, #audit .au-msg, #audit h3, #audit h4, #audit dt, #audit li')].map(e => e.textContent.trim().split(/\\s+/).filter(Boolean).length))")
    assert longest <= 3


def test_the_structure_view_sits_beside_the_audit_from_the_start(make_page):
    pg = _audited(make_page)
    pg.wait_for_selector("#audit-view .au-view:not([hidden])")
    pg.wait_for_selector("#audit-view .au-3d[data-webgl]")
    audit, view = pg.locator("#audit").bounding_box(), pg.locator("#audit-view .au-3d").bounding_box()
    assert view["x"] >= audit["x"] + audit["width"] - 1 and view["height"] > 300
    assert [t.strip() for t in pg.locator("#audit-view .au-key li").all_inner_texts()] == ["Blockers", "Warnings", "Info"]
    assert pg.locator("#audit .au-view").count() == 0
    if pg.get_attribute("#audit-view .au-3d", "data-webgl") == "on":
        pg.wait_for_selector("#audit-view .au-3d[data-shown='1']")
        assert any(c.endswith("/structure") for _, c in pg.md.calls)


def test_locate_focuses_the_structure_view_and_only_locatable_faults_have_it(make_page):
    pg = _audited(make_page)
    _card(pg, GAP).get_by_role("button", name="Locate Chain gap").click()
    pg.wait_for_selector("#audit-view .au-view:not([hidden])")
    assert _card(pg, "ligand_missing_params:None:C1").get_by_role("button", name="Locate").count() == 0
    assert not [e for e in pg.errors if "WebGL" not in e and "GL" not in e]


def test_the_audit_survives_a_second_inspect_and_rerun(make_page):
    pg = _audited(make_page)
    pg.click("#inspect")
    pg.wait_for_selector("#audit", state="hidden")
    pg.click("#audit-run")
    pg.wait_for_selector("#audit .au-card")
    assert len([c for c in _posts(pg) if c[1].endswith("/audit")]) == 2


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 375])
def test_audit_panel_has_no_axe_violations_and_does_not_scroll_the_page(make_page, width, scheme):
    pg = _audited(make_page, width=width, scheme=scheme)
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    pg.wait_for_function("document.querySelector('.au-decided').textContent === 'Decided 1/7'")
    _cell(pg, "A", 121).hover()
    assert audit(pg) == []
    found = axe_audit(pg)
    assert not found, found
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert pg.errors == [] or all("GL" in e for e in pg.errors)


def test_panel_runs_under_the_real_content_security_policy(make_hpage):
    pg = _open(make_hpage)
    _inspected(pg)
    pg.click("#audit-run")
    pg.wait_for_selector("#audit .au-card")
    _card(pg, GAP).locator('.au-opt[data-option="cap"]').click()
    pg.wait_for_selector('.au-decided:text-is("Decided 1/7")')
    _cell(pg, "A", 121).hover()
    assert pg.locator("#audit .au-tip:visible").count() == 1
    assert [e for e in pg.errors if "GL" not in e and "WebGL" not in e] == []


def test_stale_report_shows_a_one_word_tag(make_page):
    mock = AuditMock()
    mock.stale = True
    pg = _audited(make_page, Mock(mock))
    assert pg.inner_text(".au-stale") == "Stale"


def _prepare_body(pg):
    reqs = []
    pg.on("request", lambda r: reqs.append(r.post_data or "") if r.url.endswith("/mdprep/jobs") and r.method == "POST" else None)
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    return json.loads(reqs[0])


def test_prepare_carries_the_audited_job_and_omits_it_without_an_audit(make_page):
    pg = _open(make_page)
    _inspected(pg)
    assert "audit_job" not in _prepare_body(pg)
    assert _prepare_body(_audited(make_page))["audit_job"] == JOB
