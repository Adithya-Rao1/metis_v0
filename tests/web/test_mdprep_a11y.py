"""Accessibility coverage for the MD preparation page (web/mdprep.html + web/js/mdprep.js): in-house audit and real axe-core in light and
dark, in every state the page can reach (empty, inspected, prepared, running, report + 3D view), phone-width reflow, keyboard operation,
landmarks, labels and live regions. The MD prep API is mocked here (layered on the shared MockApi, which supplies the session)."""

import base64
import json
import re

import pytest
from a11y import audit, axe_audit
from mockapi import MockApi, install

JOB = "0123456789abcdef0123456789abcdef"
REPORT = "fedcba9876543210fedcba9876543210"
VIEW = "00112233445566778899aabbccddeeff"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
PDB = "ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00  0.00           N\nENDMDL\n"
SECTIONS = [
    {"step": "1", "title": "Protein", "items": [["Chains", "A"], ["Residues", "300"]], "level": "info"},
    {
        "step": "2",
        "title": "Ligand",
        "items": [["Name", "AQ4"], ["Note", "Missing atoms"]],
        "level": "warning",
    },
]
NOISE = ("GL Driver", "GPU stall", "WebGL", "swiftshader", "SwiftShader")


class MdPrepMock:
    """Stand-in for the /mdprep routes. `enabled`: server-side simulation switch; `files`: result files already present."""

    def __init__(self, enabled=True, files=("prod.xtc", "prod.tpr", "em.gro"), running=False, blockers=None):
        self.enabled, self.files, self.running, self.blockers = enabled, list(files), running, blockers or []
        self.calls = []

    def respond(self, route):
        req = route.request
        path = re.sub(r"^.*?/api", "", req.url.split("?")[0])
        m = req.method
        self.calls.append((m, path))

        def js(body, status=200):
            return route.fulfill(
                status=status, body=json.dumps(body), headers={"content-type": "application/json"}
            )

        if path == "/mdprep/forcefields":
            from backend.mdprep.forcefields import catalog

            return js(catalog())
        if path == "/mdprep/inspect":
            return js(
                {
                    "state": "done",
                    "id": JOB,
                    "result": {
                        "ok": not self.blockers,
                        "blockers": self.blockers,
                        "sections": SECTIONS,
                        "ligands": ["AQ4"],
                        "chains": ["A", "B"],
                    },
                }
            )
        if path == "/mdprep/jobs" and m == "POST":
            return js({"id": JOB})
        if path == f"/mdprep/jobs/{JOB}":
            return js({"state": "done", "result": {"entries": SECTIONS}})
        if path == f"/mdprep/jobs/{JOB}/simulation" and m == "GET":
            return js(
                {
                    "enabled": self.enabled,
                    "status": "running" if self.running else "idle",
                    "stage": "nvt" if self.running else None,
                    "total_ns": 100,
                    "done_ns": 40 if self.running else 0,
                    "ns_per_day": 55,
                    "eta_h": 2,
                    "log_tail": "step 1000\nstep 2000" if self.running else "",
                }
            )
        if path == f"/mdprep/jobs/{JOB}/files":
            return js({"needed": ["prod.xtc", "prod.tpr", "em.gro"], "present": self.files})
        if path == f"/mdprep/jobs/{JOB}/analysis":
            return js({"id": REPORT})
        if path == f"/mdprep/jobs/{REPORT}":
            return js({"state": "done", "result": {}})
        if path == f"/mdprep/jobs/{REPORT}/report":
            return route.fulfill(
                status=200,
                body="# Report\n\nThe ligand stays near its starting pose.\n",
                headers={"content-type": "text/markdown"},
            )
        if path == f"/mdprep/jobs/{REPORT}/report.json":
            return js({"figures": ["01_rmsd_plot.png", "02_contacts_map.png"]})
        if path.startswith(f"/mdprep/jobs/{REPORT}/figures/"):
            return route.fulfill(status=200, body=PNG, headers={"content-type": "image/png"})
        if path == f"/mdprep/jobs/{JOB}/viewer":
            return js({"id": VIEW})
        if path == f"/mdprep/jobs/{VIEW}":
            return js({"state": "done", "result": {}})
        if path == f"/mdprep/jobs/{VIEW}/viewer/info":
            return js({"frames": 3, "atoms": 1, "times_ns": [0, 1, 2]})
        if path == f"/mdprep/jobs/{VIEW}/viewer/traj.pdb":
            return route.fulfill(status=200, body=PDB, headers={"content-type": "text/plain"})
        return js({"detail": "not found"}, 404)


def _page(make_page, width=1280, scheme="light", mock=None):
    pg = make_page(width, 844 if width < 600 else 800, color_scheme=scheme, api=None)
    install(pg, MockApi())
    pg.md = mock or MdPrepMock()
    pg.route("**/api/mdprep/**", pg.md.respond)  # later routes win over the shared MockApi's catch-all
    pg.goto(pg.base + "/mdprep.html")
    pg.wait_for_selector("#md-frame:not([hidden])")
    pg.wait_for_load_state("networkidle")
    pg.wait_for_timeout(300)
    return pg


def _inspected(pg):
    pg.check("#src-pdb")  # upload is the default source
    pg.fill("#pdbid", "1M17")
    pg.click("#inspect")
    pg.wait_for_selector("#inspection-boxes")
    pg.wait_for_function("!document.getElementById('options').disabled")


def _prepared(pg):
    _inspected(pg)
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    pg.wait_for_selector("[data-have]")


def _reported(pg):
    _prepared(pg)
    pg.click("#make-report")
    pg.wait_for_selector("#report-text")
    pg.wait_for_selector("#report-out img")
    pg.click("#make-viewer")
    pg.wait_for_function("document.getElementById('viewer-msg').textContent.includes('unavailable') || document.getElementById('frame-t').textContent !== ''")
    pg.wait_for_timeout(300)


def _clean(pg):
    assert audit(pg) == []
    found = axe_audit(pg)
    assert not found, found


STATES = {"empty": lambda pg: None, "inspected": _inspected, "prepared": _prepared, "reported": _reported}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 360])
@pytest.mark.parametrize("state", list(STATES))
def test_mdprep_has_no_axe_or_inhouse_violations(make_page, state, width, scheme):
    pg = _page(make_page, width, scheme)
    STATES[state](pg)
    _clean(pg)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_mdprep_running_simulation_and_blocked_structure_are_clean(make_page, scheme):
    pg = _page(make_page, 1280, scheme, MdPrepMock(running=True, files=("prod.xtc",)))
    _prepared(pg)
    assert pg.is_enabled("#run-stop") and pg.is_disabled("#make-report")
    _clean(pg)
    pg2 = _page(make_page, 1280, scheme, MdPrepMock(blockers=[["ligand", "no ligand"]]))
    pg2.check("#src-pdb")
    pg2.fill("#pdbid", "1M17")
    pg2.click("#inspect")
    pg2.wait_for_function("document.getElementById('inspect-msg').textContent.includes('Blocked')")
    _clean(pg2)


@pytest.mark.parametrize("state", list(STATES))
def test_mdprep_no_horizontal_scroll_at_phone_width(make_page, state):
    pg = _page(make_page, 360)
    STATES[state](pg)
    assert pg.evaluate("document.documentElement.scrollWidth") <= 360
    assert pg.evaluate("document.body.scrollWidth") <= 360


def test_mdprep_landmarks_headings_and_title(make_page):
    pg = _page(make_page)
    _reported(pg)
    assert pg.title().strip()
    assert pg.evaluate("document.querySelectorAll('main').length") == 1
    assert pg.evaluate("document.querySelectorAll('h1').length") == 1
    levels = pg.evaluate("[...document.querySelectorAll('h1,h2,h3,h4')].map(h => Number(h.tagName[1]))")
    assert all(b - a <= 1 for a, b in zip(levels, levels[1:], strict=False)), (
        levels
    )  # no skipped heading levels
    assert pg.evaluate("document.documentElement.lang") == "en"
    assert pg.evaluate(
        "!!document.querySelector('header, [role=banner], nav, [role=navigation]')"
    )  # site chrome rendered by chrome.js


def test_mdprep_every_control_has_an_accessible_name(make_page):
    pg = _page(make_page)
    _reported(pg)
    unnamed = pg.evaluate("""() => [...document.querySelectorAll('input:not([type=hidden]),select,textarea,button,progress,[role=img],img')].filter(e => {
        const r = e.getBoundingClientRect(); if (!(r.width > 0 && r.height > 0) && !['radio', 'checkbox'].includes(e.type)) return false;
        const ids = (e.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
        const lab = (e.labels && [...e.labels].some(l => l.textContent.trim())) || e.getAttribute('aria-label') || ids.some(i => document.getElementById(i)?.textContent.trim()) || (e.textContent || '').trim() || e.getAttribute('alt');
        return !lab; }).map(e => e.id || e.tagName)""")
    assert unnamed == []


def test_mdprep_status_regions_are_live(make_page):
    pg = _page(make_page)
    for i in ("inspect-msg", "prep-msg", "upload-msg", "report-msg", "viewer-msg"):
        assert pg.get_attribute(f"#{i}", "role") == "status", i
        assert pg.get_attribute(f"#{i}", "aria-live") == "polite", i
    for i in ("inspection", "prep-out"):
        assert pg.get_attribute(f"#{i}", "aria-live") == "polite", i


def test_mdprep_validation_message_is_announced(make_page):
    pg = _page(make_page)
    pg.click("#inspect")
    pg.wait_for_function("document.getElementById('inspect-msg').textContent.length > 0")
    assert "structure file" in pg.inner_text("#inspect-msg")  # upload is the default source
    assert pg.evaluate("document.getElementById('inspect-msg').closest('[aria-live]') !== null")


def test_mdprep_keyboard_flow_and_focus_visibility(make_page):
    pg = _page(make_page)
    pg.check("#src-pdb")
    pg.focus("#pdbid")
    pg.keyboard.type("1M17")
    pg.keyboard.press("Shift+Tab")  # back to the PDB radio group
    pg.keyboard.press("ArrowDown")  # radio group: arrow keys switch source
    assert pg.is_checked("#src-up") and pg.is_enabled("#up") and pg.is_disabled("#pdbid")
    pg.keyboard.press("ArrowUp")
    assert pg.is_checked("#src-pdb") and pg.is_enabled("#pdbid")
    pg.focus("#inspect")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#inspection-boxes")
    pg.wait_for_function("!document.getElementById('options').disabled")
    # Tab order reaches every enabled control, never a positive tabindex, and every focus stop shows an outline.
    assert pg.evaluate(
        "[...document.querySelectorAll('[tabindex]')].every(e => Number(e.getAttribute('tabindex')) <= 0)"
    )
    pg.focus("#ligand")
    seen = []
    for _ in range(12):
        pg.keyboard.press("Tab")
        info = pg.evaluate("""() => { const e = document.activeElement, s = getComputedStyle(e);
            return { id: e.id, outline: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0, shadow: s.boxShadow !== 'none', border: e.matches('input,select,textarea') } }""")
        seen.append(info["id"])
        assert info["outline"] or info["shadow"] or info["border"], info
        if info["id"] == "prep":
            break
    assert "prep" in seen, seen
    pg.keyboard.press("Enter")  # submit from the keyboard
    pg.wait_for_selector("#changelog")
    assert pg.is_enabled("#dl-bundle")


def test_mdprep_disabled_fieldset_blocks_tab_into_system_options(make_page):
    pg = _page(make_page)
    assert pg.is_disabled("#ligand") and pg.is_disabled("#prep")
    assert pg.is_disabled("#pdbid")  # the PDB ID box starts disabled: upload is the default source
    pg.focus("#inspect")
    pg.keyboard.press("Tab")
    assert pg.evaluate("document.activeElement.id") not in ("ligand", "smiles", "prep")


def test_mdprep_progress_and_slider_expose_state(make_page):
    pg = _page(make_page, mock=MdPrepMock(running=True))
    _reported(pg)
    assert pg.get_attribute("#run-bar", "aria-label")
    assert pg.evaluate("document.getElementById('run-bar').value") == 40
    assert pg.get_attribute("#viewer", "role") == "img" and pg.get_attribute("#viewer", "aria-label")
    if pg.get_attribute("#viewer", "data-webgl") == "on":
        assert pg.is_enabled("#frame") and pg.is_enabled("#play")
        pg.focus("#frame")
        pg.keyboard.press("ArrowRight")
        assert "frame 1" in pg.inner_text("#frame-t")
        assert pg.evaluate("document.getElementById('frame').labels.length") == 1
    for im in pg.query_selector_all("#report-out img"):
        assert (im.get_attribute("alt") or "").strip()


def test_mdprep_page_has_no_unexpected_console_errors(make_page):
    pg = _page(make_page)
    _reported(pg)
    assert [e for e in pg.errors if not any(n in e for n in NOISE)] == []


@pytest.mark.parametrize("width", [1280, 375])
def test_mdprep_change_log_cards_are_spaced_and_page_has_no_captions(make_page, width):
    pg = _page(make_page, width)
    _prepared(pg)
    gap = pg.evaluate("parseFloat(getComputedStyle(document.getElementById('changelog')).rowGap)")
    assert gap >= 12
    pad = pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#changelog dl')).paddingTop)")
    assert pad >= 8
    tops = pg.eval_on_selector_all("#changelog section", "els => els.map(e => e.getBoundingClientRect())")
    assert all(b["top"] - a["bottom"] >= 12 for a, b in zip(tops, tops[1:]) if b["left"] == a["left"])
    assert pg.locator("figcaption, .caption, #viewer-cap, #files-have").count() == 0
    assert pg.inner_text("#md-frame").lower().count("appears here") == 0
