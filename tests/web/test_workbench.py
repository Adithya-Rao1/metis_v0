"""Structure and trajectory workbench (web/js/workbench.js) on the molecular docking and molecular dynamics pages."""

import pytest
from test_mdaudit import MockApi


def _pdb(frames=1, shift=0.0, with_ligand=True):
    out = []
    for f in range(frames):
        if frames > 1:
            out.append(f"MODEL     {f + 1:>4}")
        for i in range(12):
            x = 10 + 3.8 * i + shift * f
            out.append(f"ATOM  {i + 1:>5}  CA  ALA A{i + 1:>4}    {x:8.3f}{2.0 + 0.1 * f * (i % 2):8.3f}{3.0:8.3f}  1.00  0.00           C")
        if with_ligand:
            out.append(f"HETATM{100:>5}  C1  LIG A{200:>4}    {20.0 + shift * f:8.3f}{5.0:8.3f}{3.0:8.3f}  1.00  0.00           C")
            out.append(f"HETATM{101:>5}  O1  LIG A{200:>4}    {21.2 + shift * f:8.3f}{5.0:8.3f}{3.0:8.3f}  1.00  0.00           O")
        if frames > 1:
            out.append("ENDMDL")
    out.append("END")
    return "\n".join(out) + "\n"


def _file(name, text):
    return {"name": name, "mimeType": "text/plain", "buffer": text.encode()}


def _docking(make_page):
    pg = make_page(1280, 900, api=MockApi())
    pg.goto(pg.base + "/docking.html")
    pg.wait_for_selector("#dock-tabs:not([hidden])")
    return pg


def _viewer_tab(pg):
    pg.click("#t-viewer")
    pg.wait_for_selector("[data-testid=wb-view]")
    if pg.get_attribute("[data-testid=wb-view]", "data-webgl") == "off":
        pytest.skip("WebGL is not available in this browser")


def test_the_nav_and_headings_use_the_new_names(make_page):
    pg = _docking(make_page)
    assert [a.strip() for a in pg.locator("nav.nav a").all_inner_texts()][2:4] == ["Molecular docking", "Molecular dynamics"]
    assert pg.inner_text("h1") == "Molecular Docking"
    assert [t.strip() for t in pg.locator("#dock-tabs [role=tab]").all_inner_texts()] == ["Preparation", "Viewer"]


def test_the_viewer_tab_swaps_with_the_preparation_panel(make_page):
    pg = _docking(make_page)
    assert pg.is_visible("#dock-frame") and not pg.is_visible("#viewer-panel")
    _viewer_tab(pg)
    assert pg.is_visible("#viewer-panel") and not pg.is_visible("#dock-frame")
    assert pg.get_attribute("#t-viewer", "aria-selected") == "true"
    pg.click("#t-prep")
    assert pg.is_visible("#dock-frame")


def test_opening_files_lists_them_with_atom_counts_and_removes_them(make_page):
    pg = _docking(make_page)
    _viewer_tab(pg)
    pg.set_input_files("#st-files", [_file("one.pdb", _pdb()), _file("two.pdb", _pdb(with_ligand=False))])
    pg.wait_for_selector("[data-testid=wb-models] li >> nth=1")
    rows = pg.locator("[data-testid=wb-models] li").all_inner_texts()
    assert "one.pdb" in rows[0] and "14 atoms" in rows[0] and "two.pdb" in rows[1] and "12 atoms" in rows[1]
    pg.click("[data-model='1'] button")
    assert pg.locator("[data-testid=wb-models] li").count() == 1


def test_unsupported_and_empty_files_are_refused_with_a_message(make_page):
    pg = _docking(make_page)
    _viewer_tab(pg)
    pg.set_input_files("#st-files", [_file("notes.txt", "hello")])
    assert "format not supported" in pg.inner_text("[data-testid=wb-msg]")
    pg.set_input_files("#st-files", [_file("empty.pdb", "REMARK nothing\n")])
    pg.wait_for_function("() => document.querySelector('[data-testid=wb-msg]').textContent.includes('no atoms')")
    assert pg.locator("[data-testid=wb-models] li").count() == 0


def test_deleting_a_selection_removes_its_atoms(make_page):
    pg = _docking(make_page)
    _viewer_tab(pg)
    pg.set_input_files("#st-files", [_file("one.pdb", _pdb())])
    pg.wait_for_selector("[data-testid=wb-models] li")
    pg.fill("#st-sel", "LIG")
    pg.click("text=Delete")
    assert "12 atoms" in pg.inner_text("[data-testid=wb-models] li")
    pg.fill("#st-sel", "???")
    pg.click("text=Label")
    assert "not understood" in pg.inner_text("[data-testid=wb-msg]")


def test_the_pocket_button_lists_residues_near_the_ligand(make_page):
    pg = _docking(make_page)
    _viewer_tab(pg)
    pg.set_input_files("#st-files", [_file("one.pdb", _pdb())])
    pg.wait_for_selector("[data-testid=wb-models] li")
    pg.fill("#st-radius", "6")
    pg.click("text=Show pocket residues")
    text = pg.inner_text("[data-testid=wb-msg]")
    assert "residues within 6 Å of the ligand" in text and "A:ALA" in text


def test_selection_text_parses_to_3dmol_specs(make_page):
    pg = _docking(make_page)
    got = pg.evaluate("""async () => { const m = await import('/js/workbench.js');
      return [m.parseSelection('A:790-800, B:12'), m.parseSelection('LIG'), m.parseSelection('C'), m.parseSelection('B:ATP'), m.parseSelection('790'), m.parseSelection('??')]; }""")
    assert got[0] == [{"chain": "A", "resi": "790-800"}, {"chain": "B", "resi": "12"}]
    assert got[1] == [{"resn": "LIG"}] and got[2] == [{"chain": "C"}] and got[3] == [{"chain": "B", "resn": "ATP"}]
    assert got[4] == [{"resi": "790"}] and got[5] is None


def test_the_fitted_rmsd_ignores_translation_and_rotation_and_sees_real_change(make_page):
    pg = _docking(make_page)
    out = pg.evaluate("""async () => { const m = await import('/js/workbench.js');
      const a = [[0,0,0],[1,0,0],[0,2,0],[0,0,3],[1,1,1]];
      const moved = a.map(([x,y,z]) => [-y + 5, x + 7, z - 2]);
      const bent = a.map(([x,y,z], i) => [x + (i === 4 ? 1 : 0), y, z]);
      return [m.fittedRmsd(a, a), m.fittedRmsd(a, moved), m.fittedRmsd(a, bent), m.radiusOfGyration(a)]; }""")
    assert out[0] < 1e-6 and out[1] < 1e-6 and 0.1 < out[2] < 1 and out[3] > 0


def test_a_multi_model_file_plays_in_the_trajectory_tab(make_page):
    pg = make_page(1280, 900, api=MockApi())
    pg.goto(pg.base + "/mdprep.html")
    pg.wait_for_selector("#md-tabs:not([hidden])")
    assert [t.strip() for t in pg.locator("#md-tabs [role=tab]").all_inner_texts()] == ["Preparation", "Trajectories"]
    pg.click("#t-traj")
    pg.wait_for_selector("[data-testid=wb-view]")
    if pg.get_attribute("[data-testid=wb-view]", "data-webgl") == "off":
        pytest.skip("WebGL is not available in this browser")
    pg.set_input_files("#tr-files", [_file("run.pdb", _pdb(frames=6, shift=0.2))])
    pg.wait_for_function("() => document.querySelector('[data-testid=wb-frame]').textContent === '1 / 6'")
    assert pg.get_attribute("[data-testid=wb-slider]", "max") == "5"
    assert pg.locator("[data-testid=wb-charts] svg").count() == 2
    pg.select_option("#tr-fps", "50")
    pg.click("[data-testid=wb-play]")
    pg.wait_for_function("() => document.querySelector('[data-testid=wb-frame]').textContent === '6 / 6'")
    pg.click("[data-testid=wb-play]")
    pg.evaluate("() => { const s = document.querySelector('[data-testid=wb-slider]'); s.value = 2; s.dispatchEvent(new Event('input')); }")
    assert pg.inner_text("[data-testid=wb-frame]") == "3 / 6"


def test_a_single_frame_file_is_refused_in_the_trajectory_tab(make_page):
    pg = make_page(1280, 900, api=MockApi())
    pg.goto(pg.base + "/mdprep.html")
    pg.wait_for_selector("#md-tabs:not([hidden])")
    pg.click("#t-traj")
    pg.wait_for_selector("[data-testid=wb-view]")
    if pg.get_attribute("[data-testid=wb-view]", "data-webgl") == "off":
        pytest.skip("WebGL is not available in this browser")
    pg.set_input_files("#tr-files", [_file("one.pdb", _pdb())])
    pg.wait_for_function("() => document.querySelector('[data-testid=wb-msg]').textContent.includes('only one frame')")


def test_the_account_page_creates_lists_and_revokes_tokens(make_page):
    import json

    store = []
    pg = make_page(1280, 900, api=MockApi())

    def handler(route):
        req = route.request
        if req.method == "POST":
            body = json.loads(req.post_data)
            store.append({"id": "t1", "name": body["name"], "prefix": "mts_abcd", "scopes": body["scopes"], "created_at": "2026-12-23T00:00:00", "expires_at": "2027-03-23T00:00:00", "last_used_at": None, "revoked": False})
            return route.fulfill(status=201, content_type="application/json", body=json.dumps({"id": "t1", "token": "mts_secretvalue", "expires_at": "2027-03-23T00:00:00"}))
        if req.method == "DELETE":
            store[0]["revoked"] = True
            return route.fulfill(status=204)
        return route.fulfill(status=200, content_type="application/json", body=json.dumps(store))

    pg.route("**/api/account/tokens**", handler)
    pg.goto(pg.base + "/account.html")
    pg.wait_for_selector("#tok-create")
    pg.fill("#tok-name", "my agent")
    pg.check("#tok-run")
    pg.click("#tok-create")
    pg.wait_for_selector("[data-testid=tok-list] li")
    assert pg.input_value("#tok-value") == "mts_secretvalue"
    row = pg.inner_text("[data-testid=tok-list] li")
    assert "my agent" in row and "read run" in row
    pg.click("[data-token='t1'] button")
    pg.wait_for_function("() => document.querySelector('[data-testid=tok-list] li').textContent.includes('revoked')")


def test_the_account_page_shows_connect_commands_with_the_new_token(make_page):
    pg = make_page(1280, 900, api=MockApi())
    pg.goto(pg.base + "/account.html")
    pg.wait_for_selector("#cmd-claude")
    assert "claude mcp add --transport http metis" in pg.inner_text("#cmd-claude") and "/api/mcp" in pg.inner_text("#cmd-claude")
    assert "codex mcp add metis" in pg.inner_text("#cmd-codex") and "--bearer-token-env-var METIS_TOKEN" in pg.inner_text("#cmd-codex")


def test_the_agent_page_streams_calls_sends_instructions_and_stops_a_token(make_page):
    import json

    state = {"events": [], "msgs": [], "revoked": False}
    pg = make_page(1280, 900, api=MockApi())

    def activity(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"events": state["events"]}))
        state["events"] = []

    def messages(route):
        if route.request.method == "POST":
            state["msgs"].append({"id": len(state["msgs"]) + 1, "body": json.loads(route.request.post_data)["body"], "at": "x", "delivered": False})
            return route.fulfill(status=201, content_type="application/json", body='{"id":1}')
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"messages": state["msgs"]}))

    def tokens(route):
        if route.request.method == "DELETE":
            state["revoked"] = True
            return route.fulfill(status=204)
        body = [] if state["revoked"] else [{"id": "t1", "name": "demo", "prefix": "mts_abcd", "scopes": ["read"], "revoked": False}]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    pg.route("**/api/agent/activity**", activity)
    pg.route("**/api/agent/messages**", messages)
    pg.route("**/api/account/tokens**", tokens)
    state["events"] = [{"id": 5, "at": "2026-12-23T10:11:12+00:00", "token": "demo", "method": "POST", "route": "/projects", "tool": "create_project"}]
    pg.goto(pg.base + "/agent.html")
    pg.wait_for_selector("[data-testid=ag-feed] li")
    assert "create_project" in pg.inner_text("[data-testid=ag-feed]") and pg.inner_text("[data-testid=ag-count]") == "1 calls"
    pg.fill("#ag-text", "use gefitinib only")
    pg.click("#ag-send")
    pg.wait_for_selector("[data-testid=ag-sent] li")
    assert "use gefitinib only" in pg.inner_text("[data-testid=ag-sent]") and "waiting" in pg.inner_text("[data-testid=ag-sent]")
    pg.click("#ag-stop")
    pg.wait_for_function("() => document.querySelector('#ag-stop').disabled")
    assert state["revoked"]


def test_commands_and_knowledge_can_be_added_edited_and_deleted_on_the_agent_page(make_page):
    import json

    db = {"commands": [], "notes": []}
    pg = make_page(1280, 900, api=MockApi())

    def commands(route):
        r = route.request
        if r.method == "PUT":
            body = json.loads(r.post_data)
            db["commands"] = [c for c in db["commands"] if c["name"] != body["name"]] + [{"id": "c" + body["name"], **body}]
            return route.fulfill(status=200, content_type="application/json", body='{"id":"x"}')
        if r.method == "DELETE":
            db["commands"] = []
            return route.fulfill(status=204)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"commands": db["commands"]}))

    def notes(route):
        r = route.request
        if r.method == "POST":
            body = json.loads(r.post_data)
            db["notes"].append({"id": "n1", "title": body["title"], "size": len(body["body"])})
            return route.fulfill(status=201, content_type="application/json", body='{"id":"n1"}')
        if r.method == "DELETE":
            db["notes"] = []
            return route.fulfill(status=204)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"notes": db["notes"]}))

    pg.route("**/api/agent/commands**", commands)
    pg.route("**/api/agent/knowledge**", notes)
    pg.route("**/api/agent/activity**", lambda r: r.fulfill(status=200, content_type="application/json", body='{"latest":0,"events":[]}'))
    pg.route("**/api/agent/messages**", lambda r: r.fulfill(status=200, content_type="application/json", body='{"messages":[]}'))
    pg.route("**/api/account/tokens**", lambda r: r.fulfill(status=200, content_type="application/json", body="[]"))
    pg.goto(pg.base + "/agent.html")
    pg.wait_for_selector("#cmd-save")
    pg.fill("#cmd-name", "screen")
    pg.fill("#cmd-desc", "Screen a set")
    pg.fill("#cmd-body", "Screen {{target}} now")
    pg.click("#cmd-save")
    pg.wait_for_selector("[data-command=screen]")
    assert "/mcp__metis__screen" in pg.inner_text("[data-testid=cmd-list]")
    pg.click("[data-command=screen] >> text=Edit")
    assert pg.input_value("#cmd-body") == "Screen {{target}} now"
    pg.click("[data-command=screen] >> text=Delete")
    pg.wait_for_function("() => !document.querySelector('[data-command]')")
    pg.fill("#kn-title", "Hinge notes")
    pg.fill("#kn-body", "Met793 is the hinge residue")
    pg.click("#kn-save")
    pg.wait_for_selector("[data-note=n1]")
    assert "27 characters" in pg.inner_text("[data-testid=kn-list]")
    pg.click("[data-note=n1] >> text=Delete")
    pg.wait_for_function("() => !document.querySelector('[data-note]')")


def test_the_agent_panel_pops_up_on_any_page_when_an_agent_connects(make_page):
    import json

    state = {"calls": 0}
    pg = make_page(1280, 900, api=MockApi())

    def activity(route):
        state["calls"] += 1
        events = [] if state["calls"] < 2 else [{"id": 9, "at": "2026-12-23T10:11:12+00:00", "token": "t", "method": "GET", "route": "/agent/hello", "tool": "initialize"},
                                                {"id": 10, "at": "2026-12-23T10:11:13+00:00", "token": "t", "method": "POST", "route": "/projects", "tool": "create_project"}]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"latest": 3, "events": events}))

    pg.route("**/api/agent/activity**", activity)
    pg.goto(pg.base + "/app.html")
    pg.wait_for_selector("[data-testid=agent-dock]", state="attached")
    assert not pg.is_visible("[data-testid=agent-dock]")
    pg.wait_for_selector("[data-testid=agent-dock]", state="visible", timeout=15000)
    assert "create_project" in pg.inner_text("[data-testid=dock-feed]")
    pg.click("[data-testid=agent-dock] >> text=Close")
    assert not pg.is_visible("[data-testid=agent-dock]")
