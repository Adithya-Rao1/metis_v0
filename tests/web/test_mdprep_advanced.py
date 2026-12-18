"""MD preparation, advanced mode in the browser: hidden unless the server flag is on; the form builds the spec the API takes;
the protocol of a prepared job can be edited; a recipe can be saved and loaded."""

import json

from mockapi import MockApi, install
from test_mdprep_a11y import JOB, MdPrepMock, _inspected, _prepared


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
