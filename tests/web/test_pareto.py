"""Pareto explorer: pure logic (CSV parsing and matching, classes, scaling, keyboard moves) and the page against the MOCK API
with a 12-compound response fixture shaped like the POST /projects/{id}/pareto contract."""
import json

from a11y import audit
from mockapi import PID, MockApi

PAGE = f"pareto.html?p={PID}"
NAMES = ["LogD window", "Vina"]
WINDOW = (1.0, 3.0)
# (label, logd [low, high], vina)
RAW = [
    ("erlotinib", 2.9, 0.4, -9.1), ("gefitinib", 3.7, 0.6, -8.8), ("lapatinib", 5.1, 0.8, -9.6), ("afatinib", 2.2, 0.5, -8.2),
    ("osimertinib", 3.3, 0.4, -9.3), ("icotinib", 2.6, 0.9, -7.9), ("neratinib", 4.4, 0.5, -9.0), ("dacomitinib", 3.9, 0.7, -8.4),
    ("vandetanib", 4.8, 0.6, -7.2), ("canertinib", 3.1, 0.6, -8.6), ("brigatinib", 2.0, 0.5, -8.0), (None, 1.4, 0.3, None),
]


def dist(v):
    return max(WINDOW[0] - v, v - WINDOW[1], 0.0)


def build_fixture():
    comps = []
    for i, (label, logd, half, vina) in enumerate(RAW):
        vals = {"LogD window": {"value": logd, "low": logd - half, "high": logd + half}}
        if vina is not None:
            vals["Vina"] = {"value": vina, "low": None, "high": None}
        comps.append({"compound_id": f"cccccccc-0000-4000-8000-{i + 1:012d}" if i < 4 else f"cccccccc-0000-4000-8000-0000000001{i:02d}", "label": label, "smiles": "C" * (i + 1), "complete": vina is not None, "values": vals})

    def point(c):
        return dist(c["values"]["LogD window"]["value"]), c["values"]["Vina"]["value"]

    def best(c):
        v = c["values"]["LogD window"]
        return dist(v["value"]) if dist(v["low"]) == 0 or dist(v["high"]) == 0 or (v["low"] < WINDOW[0] < v["high"]) else min(dist(v["low"]), dist(v["high"])), v

    def worst(c):
        v = c["values"]["LogD window"]
        return max(dist(v["low"]), dist(v["high"]))

    done = [c for c in comps if c["complete"]]
    for c in comps:
        c.update(on_point_front=False, on_interval_front=False, dominated_by_point=0, dominated_by_interval=0)
    for c in done:
        for o in done:
            if o is c:
                continue
            pa, pb = point(o), point(c)
            if all(x <= y for x, y in zip(pa, pb)) and pa != pb:
                c["dominated_by_point"] += 1
            if worst(o) <= best(c)[0] and o["values"]["Vina"]["value"] <= c["values"]["Vina"]["value"] and (worst(o), o["values"]["Vina"]["value"]) != (best(c)[0], c["values"]["Vina"]["value"]):
                c["dominated_by_interval"] += 1
        c["on_point_front"] = c["dominated_by_point"] == 0
        c["on_interval_front"] = c["dominated_by_interval"] == 0
    return {"objectives": NAMES, "n_compounds": 12, "n_scored": len(done), "front_point": sum(c["on_point_front"] for c in done),
            "front_interval": sum(c["on_interval_front"] for c in done), "missing": {"Vina": [comps[11]["compound_id"]]}, "compounds": comps}


FIX = build_fixture()


def lib(pg, expr, arg=None):
    return pg.evaluate(f"async (a) => {{ const m = await import('/js/paretolib.js'); return ({expr}); }}", arg)


def open_page(make_page, **kw):
    api = MockApi()
    api.overrides[("POST", rf"/projects/{PID}/pareto")] = (200, FIX, {})
    pg = make_page(1280, 900, api=api, **kw)
    pg.goto(pg.base + "/" + PAGE)
    pg.wait_for_selector("[data-pick]")
    return pg, api


def run(pg, wait=True):
    pg.check("[data-pick=logd]")
    pg.check("[data-pick=ames]")
    pg.fill("[data-endpoint=logd] input[type=text]", "LogD window")
    pg.fill("[data-endpoint=ames] input[type=text]", "Vina")
    pg.fill("[data-endpoint=logd] input[type=number] >> nth=0", "1")
    pg.fill("[data-endpoint=logd] input[type=number] >> nth=1", "3")
    pg.select_option("[data-direction=ames]", "lower")
    pg.click("#pf-run")
    if wait:
        pg.wait_for_selector("#pf-result:not([hidden]) circle")


def test_fixture_is_non_trivial():
    assert 3 <= FIX["front_point"] < FIX["front_interval"] <= FIX["n_scored"] == 11


def test_csv_parse_and_match(make_page):
    pg = make_page(api=None)
    pg.goto(pg.base + "/index.html")
    text = 'label;Vina;Vina_low;Vina_high;note\r\n"cmpd 1";-8,1;;;a\r\ncmpd 3;-7.5;-8;-7;b\r\nCCO;-6;;;c\r\nmissing;-5;;;d\r\n'
    rows = lib(pg, "m.parseCsv(a)", text)
    assert rows[0] == ["label", "Vina", "Vina_low", "Vina_high", "note"] and len(rows) == 5
    comps = [{"id": "i1", "label": "cmpd 1", "smiles": "CCO", "canonical_smiles": "CCO"}, {"id": "i2", "label": "cmpd 2", "smiles": "CC", "canonical_smiles": "CC"},
             {"id": "i3", "label": "CMPD 3", "smiles": "C", "canonical_smiles": "C"}]
    csv = "label,Vina,Vina_low,Vina_high\ncmpd 1,-8.1,,\ncmpd 3,-7.5,-8,-7\nCCO,-6,,\nnope,-5,,\n"
    out = lib(pg, "m.matchCustom(m.parseCsv(a.t), a.c)", {"t": csv, "c": comps})
    assert [p["name"] for p in out["props"]] == ["Vina"]
    assert out["props"][0]["values"]["i3"] == {"value": -7.5, "low": -8, "high": -7}
    assert out["props"][0]["values"]["i1"] == {"value": -6, "low": None, "high": None}   # CCO row matched by SMILES and overwrote
    assert out["unmatchedRows"] == ["nope"] and out["unmatchedCompounds"] == ["i2"]
    bad = lib(pg, "m.matchCustom(m.parseCsv(a.t), a.c)", {"t": "label,P\ncmpd 1,abc\n", "c": comps})
    assert bad["props"] == [] and any("not a number" in p for p in bad["problems"])


def test_request_and_validation(make_page):
    pg = make_page(api=None)
    pg.goto(pg.base + "/index.html")
    objs = [{"name": "A", "source": "model", "endpoint": "logd", "higher": True, "window": [1, 3]},
            {"name": "B", "source": "custom", "values": {"x": {"value": 1, "low": None, "high": None}}, "higher": False, "window": None}]
    body = lib(pg, "m.buildRequest(a)", objs)
    assert body == {"objectives": [{"name": "A", "source": "model", "higher_is_better": True, "endpoint": "logd", "window": [1, 3]},
                                   {"name": "B", "source": "custom", "higher_is_better": False, "values": {"x": {"value": 1, "low": None, "high": None}}}]}
    assert lib(pg, "m.validateObjectives(a)", objs) is None
    assert "at least two" in lib(pg, "m.validateObjectives(a)", objs[:1])
    assert "twice" in lib(pg, "m.validateObjectives(a)", [objs[0], {**objs[1], "name": "A"}])
    assert "printable" in lib(pg, "m.validateObjectives(a)", [objs[0], {**objs[1], "name": "B" + "x" * 64}])
    assert lib(pg, "m.validateObjectives(a)", [objs[0], {**objs[1], "name": "IC50 (nM) <5"}]) is None
    assert "below" in lib(pg, "m.validateObjectives(a)", [{**objs[0], "window": [3, 1]}, objs[1]])


def test_classes_scaling_and_keyboard_logic(make_page):
    pg = make_page(api=None)
    pg.goto(pg.base + "/index.html")
    classes = lib(pg, "a.compounds.map((c) => m.frontClass(c))", FIX)
    assert classes.count("both") == sum(c["on_point_front"] and c["on_interval_front"] for c in FIX["compounds"])
    assert classes.count("dominated") == sum(not c["on_point_front"] and not c["on_interval_front"] for c in FIX["compounds"])
    assert set(classes) <= {"both", "point", "interval", "dominated"}
    split = lib(pg, "(() => { const r = m.plotPoints(a.compounds, 'LogD window', 'Vina'); return [r.scored.length, r.unscored.map((u) => u.missing)]; })()", FIX)
    assert split == [11, [["Vina"]]]
    dom = lib(pg, "m.axisDomain(a.compounds, (c) => c.values['LogD window'])", FIX)
    lo, hi = min(r[1] for r in RAW), max(r[1] for r in RAW)
    assert abs(dom[0] - (lo - 0.06 * (hi - lo))) < 1e-9 and abs(dom[1] - (hi + 0.06 * (hi - lo))) < 1e-9
    assert lib(pg, "m.axisDomain([], () => null)") == [0, 1] and lib(pg, "m.axisDomain([{v: {value: 2}}], (i) => i.v)") == [1.5, 2.5]
    assert lib(pg, "m.scaleLinear([0, 10], [100, 200])(5)") == 150
    assert lib(pg, "m.niceTicks(0, 10, 5)") == [0, 2, 4, 6, 8, 10]
    grid = [{"px": 0, "py": 0}, {"px": 10, "py": 0}, {"px": 0, "py": 10}, {"px": 30, "py": 2}]
    assert lib(pg, "[m.neighbor(a, 0, 'right'), m.neighbor(a, 0, 'down'), m.neighbor(a, 0, 'left'), m.neighbor(a, 1, 'right')]", grid) == [1, 2, 0, 3]
    rows = lib(pg, "m.tableRows(a, [], {mode: 'point', frontOnly: true, query: '', sortKey: 'Vina', sortDir: 'asc'}).map((c) => c.compound_id)", FIX)
    keep = [c for c in FIX["compounds"] if c["on_point_front"]]
    assert rows == [c["compound_id"] for c in sorted(keep, key=lambda c: c["values"]["Vina"]["value"])]
    csv = lib(pg, "m.tableCsv([{label: '=cmd', smiles: 'C,C', values: {A: {value: 1, low: 0, high: 2}}, on_point_front: true, on_interval_front: true, dominated_by_point: 0}], ['A'], 'point')")
    assert csv.splitlines()[1] == "'=cmd,\"C,C\",1,0,2,true,true,0"


def test_explorer_posts_objectives_and_colors_by_front(make_page):
    pg, api = open_page(make_page)
    run(pg)
    sent = [c for c in api.calls if c[0] == "POST" and c[1].endswith("/pareto")][-1][2]
    assert sent == {"objectives": [{"name": "Vina", "source": "model", "higher_is_better": False, "endpoint": "ames"},
                                   {"name": "LogD window", "source": "model", "higher_is_better": False, "endpoint": "logd", "window": [1.0, 3.0]}]}
    assert pg.locator("circle.pf-pt").count() == 11
    for cls in ("both", "point", "interval", "dominated"):
        n = sum(1 for c in FIX["compounds"] if c["complete"] and {"both": c["on_point_front"] and c["on_interval_front"], "point": c["on_point_front"] and not c["on_interval_front"],
                                                                   "interval": c["on_interval_front"] and not c["on_point_front"], "dominated": not c["on_point_front"] and not c["on_interval_front"]}[cls])
        assert pg.locator(f"circle[data-class={cls}]").count() == n
    counts = pg.inner_text("[data-testid=pf-counts]")
    assert f"{FIX['front_point']}/12" in counts and f"{FIX['front_interval']}/12" in counts
    assert "(1)" in pg.inner_text("[data-testid=pf-unscored]") and "(Vina)" in pg.inner_text("[data-testid=pf-unscored]")
    pg.check("input[name=pf-mode][value=interval]")
    assert pg.locator("input[name=pf-mode][value=interval]").is_checked()


def test_tooltip_keyboard_selection_and_detail(make_page):
    pg, _ = open_page(make_page)
    run(pg)
    erl = FIX["compounds"][0]
    pg.hover(f"circle[data-compound='{erl['compound_id']}']")
    tip = pg.inner_text("[data-testid=pf-tip]")
    assert "erlotinib" in tip and "Dominating compounds" in tip and "[2.50, 3.30]" in tip
    pg.focus("circle.pf-pt[tabindex='0']")
    first = pg.evaluate("document.activeElement.dataset.compound")
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowDown")
    moved = pg.evaluate("document.activeElement.dataset.compound")
    assert moved != first and pg.locator("circle.pf-pt[tabindex='0']").count() == 1
    pg.keyboard.press("Enter")
    assert pg.evaluate("document.activeElement.dataset.compound") == moved
    cid = erl["compound_id"]
    pg.click(f"circle[data-compound='{cid}']")
    pg.wait_for_selector("[data-testid=pf-detail] img")
    assert f"compound.html?p={PID}&c={cid}&e=" in pg.get_attribute("[data-testid=pf-detail] a", "href")
    assert f"/compounds/{cid}/depiction.svg" in pg.get_attribute("[data-testid=pf-detail] img", "src")
    assert pg.locator(f"tr[data-row='{cid}'].pf-sel").count() == 1


def test_bars_axes_table_filter_sort_and_export(make_page):
    pg, _ = open_page(make_page)
    run(pg)
    assert pg.locator("line.pf-bar").count() == 0
    pg.check("#pf-bars")
    assert pg.locator("line.pf-bar").count() == 11 and pg.locator("rect.pf-win").count() == 1
    pg.select_option("#pf-x", "Vina")
    pg.select_option("#pf-y", "LogD window")
    assert pg.locator("rect.pf-win").count() == 1
    assert pg.locator("#pf-tbody tr").count() == 12
    pg.check("#pf-front-only")
    assert pg.locator("#pf-tbody tr").count() == FIX["front_point"]
    pg.uncheck("#pf-front-only")
    pg.fill("#pf-search", "nib")
    n = sum(1 for r in RAW if r[0] and "nib" in r[0])
    assert pg.locator("#pf-tbody tr").count() == n
    pg.fill("#pf-search", "")
    pg.click("[data-sort=Vina]")
    vals = [t for t in pg.locator("#pf-tbody tr td:nth-child(5)").all_inner_texts() if t]
    assert vals == sorted(vals, key=float) and pg.get_attribute("[data-sort=Vina] >> xpath=..", "aria-sort") == "ascending"
    with pg.expect_download() as dl:
        pg.click("#pf-export")
    assert dl.value.suggested_filename == "metis_pareto.csv"


def test_custom_csv_objective_is_sent_inline_and_unmatched_reported(make_page):
    pg, api = open_page(make_page)
    pg.click("#pf-custom-box summary")
    pg.fill("#pf-csv-text", "label,Affinity,Affinity_low,Affinity_high\ncmpd 1,-8.1,-9,-7\ncmpd 2,-7,,\nghost,1,,\n")
    pg.click("#pf-csv-parse")
    rep = pg.inner_text("[data-testid=pf-csv-report]")
    assert "Unmatched rows (1): ghost" in rep and "Compounds without a data row (2)" in rep
    pg.check("[data-pick=logd]")
    pg.select_option("[data-custom=Affinity] select", "lower")
    pg.fill("[data-custom=Affinity] input[type=text]", "Affinity fit")
    pg.click("#pf-run")
    pg.wait_for_selector("#pf-result:not([hidden]) circle")
    obj = [c for c in api.calls if c[1].endswith("/pareto")][-1][2]["objectives"][1]
    assert obj["name"] == "Affinity fit" and obj["source"] == "custom" and obj["higher_is_better"] is False and "endpoint" not in obj
    assert obj["values"]["cccccccc-0000-4000-8000-000000000001"] == {"value": -8.1, "low": -9, "high": -7} and len(obj["values"]) == 2


def test_validation_and_server_errors_and_hostile_text(make_page):
    pg, api = open_page(make_page)
    pg.click("#pf-run")
    assert "at least two" in pg.inner_text("#pf-msg")
    assert not [c for c in api.calls if c[1].endswith("/pareto")]
    api.overrides[("POST", rf"/projects/{PID}/pareto")] = (422, {"detail": "objective Vina has no values"}, {})
    run(pg, wait=False)
    pg.wait_for_function("document.getElementById('pf-msg').textContent.includes('no values')")
    assert pg.locator("#pf-result:not([hidden])").count() == 0
    hostile = json.loads(json.dumps(FIX))
    hostile["compounds"][0]["label"] = '<img src=x onerror="window.__xss=1">'
    api.overrides[("POST", rf"/projects/{PID}/pareto")] = (200, hostile, {})
    pg.click("#pf-run")
    pg.wait_for_selector("#pf-result:not([hidden]) circle")
    assert "<img" in pg.inner_text("#pf-tbody") and pg.evaluate("window.__xss") is None


def test_empty_project_and_missing_id(make_page):
    pg = make_page(api=MockApi(projects=False))
    pg.goto(pg.base + "/" + PAGE)
    pg.wait_for_selector("[data-state=empty]")
    pg2 = make_page()
    pg2.goto(pg2.base + "/pareto.html")
    pg2.wait_for_selector("[data-state=empty]")


def test_500_points_render_quickly(make_page):
    pg, api = open_page(make_page)
    big = json.loads(json.dumps(FIX))
    base = big["compounds"][:11]
    big["compounds"] = [{**base[i % 11], "compound_id": f"cccccccc-0000-4000-8000-{i:012d}", "label": f"c{i}"} for i in range(500)]
    api.overrides[("POST", rf"/projects/{PID}/pareto")] = (200, big, {})
    run(pg)
    pg.wait_for_function("document.querySelectorAll('circle.pf-pt').length === 500")
    t = pg.evaluate("() => { const t = performance.now(); document.getElementById('pf-bars').click(); return performance.now() - t; }")
    assert t < 1500


def test_no_serious_a11y_issues_light_and_dark(make_page):
    for scheme in ("light", "dark"):
        pg, _ = open_page(make_page, color_scheme=scheme)
        run(pg)
        pg.select_option("#pf-x", "Vina")
        assert audit(pg) == []
