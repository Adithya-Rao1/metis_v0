"""MD preparation, advanced mode in the browser: hidden unless the server flag is on; the form builds the spec the API takes;
the protocol of a prepared job can be edited; a recipe can be saved and loaded."""

import json

from mockapi import MockApi, install
from test_mdprep_a11y import JOB, MdPrepMock, _inspected, _prepared


ADV = "aaaaaaaabbbbbbbbccccccccdddddddd"


class AdvMock(MdPrepMock):
    def __init__(self):
        super().__init__()
        self.posted = []

    def respond(self, route):
        req = route.request
        if req.method == "POST" and req.url.split("?")[0].endswith(("/mdprep/jobs", f"/mdprep/jobs/{JOB}/protocol")):
            self.posted.append((req.url.split("/api")[-1], json.loads(req.post_data or "{}")))
            if req.url.endswith("/protocol"):
                return route.fulfill(status=200, body=json.dumps({"stages": ["em", "eq1", "prod"], "prod_ns": 1}), headers={"content-type": "application/json"})
        path = req.url.split("?")[0]
        if path.endswith("/mdprep/advinspect"):
            return route.fulfill(status=202, body=json.dumps({"id": ADV}), headers={"content-type": "application/json"})
        if path.endswith(f"/mdprep/jobs/{ADV}"):
            res = {"ph": 7.0, "titratable": [{"chain": "A", "resnum": 1, "resname": "HIS", "pka": 7.6, "model_pka": 6.5, "state": "HIP", "shifted": True}],
                   "termini": [{"chain": "A", "n_truncated": True, "c_truncated": False}], "disulfides": []}
            return route.fulfill(status=200, body=json.dumps({"state": "done", "result": res}), headers={"content-type": "application/json"})
        if req.url.split("?")[0].endswith("/structure"):
            return route.fulfill(status=200, body=json.dumps({"format": "pdb", "text": _pdb3d()}), headers={"content-type": "application/json"})
        if req.url.split("?")[0].endswith(f"/mdprep/jobs/{JOB}/recipe"):
            return route.fulfill(status=200, body=json.dumps({"request": {}, "advanced": {}}), headers={"content-type": "application/json"})
        return super().respond(route)


def _page(make_page, on):
    pg = make_page(1280, 900, api=None)
    api = MockApi()
    api.md_advanced = on
    install(pg, api)
    pg.md = AdvMock()
    pg.route("**/api/mdprep/**", pg.md.respond)
    pg.goto(pg.base + "/mdprep.html")
    pg.wait_for_selector("#md-frame:not([hidden])")
    pg.wait_for_load_state("networkidle")
    return pg


def test_hidden_when_the_server_flag_is_off(make_page):
    pg = _page(make_page, False)
    assert pg.locator("#adv-wrap").is_hidden()
    _prepared(pg)
    assert pg.locator("#edit-protocol").count() == 0
    assert "advanced" not in pg.md.posted[-1][1]
    assert not pg.errors


def test_standard_request_has_no_advanced_field_even_when_enabled(make_page):
    pg = _page(make_page, True)
    assert pg.locator("#adv-wrap").is_visible()
    _prepared(pg)
    assert "advanced" not in pg.md.posted[0][1]


def test_form_builds_the_spec(make_page):
    pg = _page(make_page, True)
    _inspected(pg)
    pg.click("#adv-wrap summary")
    pg.click("text=Add residue")
    pg.fill(".adv-list input.num >> nth=0", "42")
    pg.select_option("#adv select >> nth=0", "HIP")  # the first select is the protonation state
    pg.click("text=Add mutation")
    pg.check("label:has-text('ZN') input")
    pg.check("text=Customise the protocol")
    pg.check("text=Define my own stages")
    pg.click("text=Add stage")
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    body = pg.md.posted[0][1]["advanced"]
    assert body["protonation"][0]["resnum"] == 42 and body["ions"] == ["ZN"]
    assert body["mutations"][0]["to"] == "ALA"
    assert len(body["protocol"]["equil"]) == 6 and body["protocol"]["thermostat"]["type"] == "v-rescale"
    assert not pg.errors


def test_edit_protocol_of_a_prepared_job(make_page):
    pg = _page(make_page, True)
    _prepared(pg)
    pg.click("#edit-protocol")
    pg.check("#protocol-edit >> text=Customise the protocol")
    pg.click("#apply-protocol")
    pg.wait_for_selector("text=Protocol updated")
    path, body = pg.md.posted[-1]
    assert path.endswith("/protocol") and body["protocol"]["seed"] == 20260101
    assert not pg.errors


def test_recipe_load_fills_the_form(make_page):
    pg = _page(make_page, True)
    _inspected(pg)
    pg.click("#adv-wrap summary")
    pg.set_input_files("input[aria-label='Load recipe']", files=[{"name": "r.json", "mimeType": "application/json", "buffer": json.dumps({"advanced": {"mutations": [{"chain": "A", "resnum": 7, "to": "GLY"}], "water": {"mode": "all"}}}).encode()}])
    pg.wait_for_selector("text=Waters to keep")
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    body = pg.md.posted[0][1]["advanced"]
    assert body["mutations"] == [{"chain": "A", "resnum": 7, "to": "GLY"}] and body["water"]["mode"] == "all"


def _pdb3d():
    rows, n = [], 0

    def a(name, res, chain, num, x, y, z, el, het=False):
        nonlocal n
        n += 1
        rows.append(f"{'HETATM' if het else 'ATOM  '}{n:5d} {name:<4} {res:>3} {chain}{num:4d}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00          {el:>2}")

    for num, (res, x) in enumerate([("HIS", 0), ("CYS", 4), ("LEU", 8), ("CYS", 12)], 1):
        for k, nm in enumerate(["N", "CA", "C", "O", "CB"]):
            a(nm, res, "A", num, x + k * 0.7, 0.0, 0.0, nm[0])
    a("SG", "CYS", "A", 2, 5.0, 1.0, 0.0, "S")
    a("SG", "CYS", "A", 4, 5.0, 3.0, 0.0, "S")  # 2.0 A from the first sulfur: a disulfide by geometry
    a("ZN", "ZN", "A", 101, 20.0, 5.0, 5.0, "ZN", het=True)
    a("O", "HOH", "A", 201, 6.0, 6.0, 6.0, "O", het=True)
    return "\n".join(rows) + "\nEND\n"


def _with_3d(pg):
    pg.check("#src-up")
    pg.set_input_files("#up", files=[{"name": "s.pdb", "mimeType": "chemical/x-pdb", "buffer": _pdb3d().encode()}])
    pg.click("#inspect")
    pg.wait_for_selector("#inspection-boxes")
    pg.wait_for_function("!document.getElementById('options').disabled")
    pg.click("#adv-wrap summary")
    pg.wait_for_selector("#adv-3d:not([hidden])")


def _pick(pg, ref):
    pg.fill("#adv-goto", ref)
    pg.click("#adv-goto-btn")


def test_3d_editor_edits_the_spec_by_selecting_residues(make_page):
    pg = _page(make_page, True)
    _with_3d(pg)
    assert pg.get_attribute("#adv-view", "data-webgl") == "on"
    _pick(pg, "A1")  # HIS: protonation
    pg.select_option("#adv-sel select >> nth=0", "HIP")
    pg.click("#adv-sel button:has-text('Set') >> nth=0")
    _pick(pg, "A3")  # LEU: mutation
    pg.select_option("#adv-sel select >> nth=0", "ALA")
    pg.click("#adv-sel button:has-text('Set') >> nth=0")
    _pick(pg, "A2")  # CYS in a detected disulfide: break it
    pg.click("#adv-sel button:has-text('Break disulfide')")
    pg.click("#adv-view", position={"x": 5, "y": 5})  # a click on the canvas must not break anything
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    spec = pg.md.posted[0][1]["advanced"]
    assert spec["protonation"] == [{"chain": "A", "resnum": 1, "state": "HIP"}]
    assert spec["mutations"] == [{"chain": "A", "resnum": 3, "to": "ALA"}]
    assert spec["disulfides"]["mode"] == "none"
    assert not pg.errors


def test_3d_editor_bonds_two_cysteines_and_keeps_an_ion(make_page):
    pg = _page(make_page, True)
    _with_3d(pg)
    _pick(pg, "A2")
    pg.click("#adv-sel button:has-text('Break disulfide')")
    _pick(pg, "A2")
    pg.click("#adv-sel button:has-text('Bond to another cysteine')")
    assert "second cysteine" in pg.inner_text("#adv-sel")
    _pick(pg, "A4")
    pg.fill("#adv-goto", "A101")
    pg.click("#adv-goto-btn")
    pg.click("#adv-sel button:has-text('Keep ZN')")
    pg.click("#prep")
    pg.wait_for_selector("#changelog")
    spec = pg.md.posted[0][1]["advanced"]
    assert spec["disulfides"] == {"mode": "explicit", "pairs": [[{"chain": "A", "resnum": 2}, {"chain": "A", "resnum": 4}]]}
    assert spec["ions"] == ["ZN"]


def test_unknown_residue_is_reported(make_page):
    pg = _page(make_page, True)
    _with_3d(pg)
    _pick(pg, "A99")
    assert "not in the structure" in pg.inner_text("#adv-sel")


def test_3d_editor_open_state_has_no_serious_accessibility_violations(make_page):
    from a11y import audit, axe_audit

    for scheme in ("light", "dark"):
        pg = make_page(1280, 900, api=None, color_scheme=scheme)
        api = MockApi()
        api.md_advanced = True
        install(pg, api)
        pg.md = AdvMock()
        pg.route("**/api/mdprep/**", pg.md.respond)
        pg.goto(pg.base + "/mdprep.html")
        pg.wait_for_selector("#md-frame:not([hidden])")
        _with_3d(pg)
        _pick(pg, "A1")
        pg.check("text=Customise the protocol")
        assert axe_audit(pg) == [], scheme
        assert not audit(pg), scheme


def test_pka_values_and_end_facts_appear_in_the_editor(make_page):
    pg = _page(make_page, True)
    _with_3d(pg)
    pg.wait_for_selector("#adv-pka button")
    assert "A1 HIS 7.6" in pg.inner_text("#adv-pka")
    pg.click("#adv-pka button")  # selecting from the list opens the residue
    text = pg.inner_text("#adv-sel")
    assert "PROPKA pKa 7.60" in text and "the tool uses HIP" in text and "shifted" in text
    assert "missing residues in the structure, so by default it is capped" in text  # residue 1 is the chain's first
    assert not pg.errors
