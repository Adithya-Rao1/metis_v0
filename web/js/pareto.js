// Pareto explorer for one project: choose objectives, POST /projects/{id}/pareto, explore fronts in a scatter and a table.
import { el, qsId, svg as sv, renderChrome, say, showError, showLoading, stateBox } from "./chrome.js";
import { describeEndpoint } from "./endpoints.js";
import { SharedViewer } from "./viewer.js";
import { fillUncertainty } from "./ucards.js";
import { authed, depictionUrl, describeError, get, post, requireSession, saveBlob } from "./api.js";
import {
  CLASS_TEXT, axisDomain, buildRequest, dominators, fmtNum, fmtValue, frontClass, matchCustom, neighbor, niceTicks, onFront, parseCsv,
  plotPoints, scaleLinear, tableCsv, tableRows, validateObjectives,
} from "./paretolib.js";

const $ = (id) => document.getElementById(id);
const user = await requireSession();
const pid = qsId("p");
renderChrome({ current: "app.html", crumb: "Projects / Pareto analysis", user });
const page = $("page-state");
const W = 640, H = 420, M = { l: 52, r: 16, t: 14, b: 40 };

if (!pid) {
  page.replaceChildren(stateBox("empty", "No project selected."));
  page.append(el("p", {}, el("a", { class: "btn", href: "app.html", text: "Projects" })));
} else load();

async function load() {
  showLoading(page, "Loading project");
  $("back").href = `app.html?p=${pid}`;
  let project, models;
  try { [project, models] = await authed(() => Promise.all([get(`/projects/${pid}`), get("/models")])); } catch (e) { return showError(page, e, load); }
  const compounds = project.compounds;
  const endpoints = [...new Set(compounds.flatMap((c) => c.predictions.map((x) => x.prediction.endpoint)))].sort();
  if (!compounds.length) { page.replaceChildren(stateBox("empty", "No compounds or predictions in this project.")); return; }
  page.replaceChildren();
  $("pf-view").hidden = false;
  document.title = `Pareto analysis, ${project.name} | Metis`;
  document.querySelector(".crumb").textContent = `Projects / ${project.name} / Pareto analysis`;
  start(project, models.models, endpoints);
}

function start(project, cards, endpoints) {
  const compounds = project.compounds;
  const cardOf = Object.fromEntries(cards.map((m) => [m.endpoint, m]));
  const nameOf = (c, i) => c.label || `Compound ${i + 1}`;
  const labelById = Object.fromEntries(compounds.map((c, i) => [c.id, nameOf(c, i)]));
  const titleOf = (e) => { const t = describeEndpoint(cardOf[e] || { endpoint: e }).title, u = cardOf[e]?.units; return u && !t.toLowerCase().includes(u.toLowerCase()) ? `${t} (${u})` : t; };
  const models = endpoints.map((e) => ({ endpoint: e, title: titleOf(e), on: false, name: titleOf(e), higher: typeof cardOf[e]?.higher_is_better === "boolean" ? cardOf[e].higher_is_better : true, lo: "", hi: "" }));
  let customs = [];
  const S = { result: null, mode: "point", x: null, y: null, bars: false, sel: null, active: 0, frontOnly: false, query: "", sortKey: "label", sortDir: "asc", objs: [] };

  // ---------------------------------------------------------------- objectives
  function dirSelect(o, label) {
    return el("select", { "aria-label": `Optimization direction for ${label}`, "data-direction": label, onchange: (ev) => { o.higher = ev.target.value === "higher"; } },
      el("option", { value: "higher", text: "Maximize", selected: o.higher }), el("option", { value: "lower", text: "Minimize", selected: !o.higher }));
  }
  function nameInput(o, id) {
    return [el("label", { class: "sr", for: id, text: `Name for ${o.name}` }), el("input", { id, type: "text", maxlength: "64", value: o.name, autocomplete: "off", oninput: (ev) => { o.name = ev.target.value; } })];
  }
  function windowInputs(o, id) {
    const num = (k, ph) => el("input", { id: `${id}-${k}`, type: "number", step: "any", placeholder: ph, value: o[k], "aria-label": `Window ${ph} for ${o.name}`, oninput: (ev) => { o[k] = ev.target.value; } });
    return [el("span", { class: "legend", text: "Target window" }), num("lo", "Lower"), num("hi", "Upper")];
  }
  function renderObjectives() {
    $("pf-model").replaceChildren(...(models.length ? models.map((o, i) => el("div", { class: "pf-row", "data-endpoint": o.endpoint },
      el("label", { class: "inline" }, el("input", { type: "checkbox", "data-pick": o.endpoint, checked: o.on, onchange: (ev) => { o.on = ev.target.checked; } }), el("b", { text: o.title })),
      ...nameInput(o, `pf-mn-${i}`), dirSelect(o, o.endpoint), ...windowInputs(o, `pf-mw-${i}`)))
      : [stateBox("empty", "No predictions available.")]));
    $("pf-custom").replaceChildren(...customs.map((o, i) => el("div", { class: "pf-row", "data-custom": o.name },
      el("span", { class: "chip", text: `User-supplied, n = ${Object.keys(o.values).length}` }),
      ...nameInput(o, `pf-cn-${i}`), dirSelect(o, o.name), ...windowInputs(o, `pf-cw-${i}`),
      el("button", { class: "btn small", type: "button", "aria-label": `Remove ${o.name}`, text: "Remove", onclick: () => { customs = customs.filter((x) => x !== o); renderObjectives(); } }))));
  }

  // ---------------------------------------------------------------- custom CSV
  function readCsv(text) {
    const m = matchCustom(parseCsv(text), compounds);
    const report = $("pf-csv-report");
    const lines = [];
    if (m.props.length) lines.push(`Properties parsed: ${m.props.length}. Compounds matched: ${compounds.length - m.unmatchedCompounds.length}/${compounds.length}.`);
    if (m.unmatchedRows.length) lines.push(`Unmatched rows (${m.unmatchedRows.length}): ${m.unmatchedRows.slice(0, 8).join(", ")}${m.unmatchedRows.length > 8 ? ", ..." : ""}.`);
    if (m.props.length && m.unmatchedCompounds.length) lines.push(`Compounds without a data row (${m.unmatchedCompounds.length}): ${m.unmatchedCompounds.slice(0, 8).map((id) => labelById[id]).join(", ")}${m.unmatchedCompounds.length > 8 ? ", ..." : ""}.`);
    lines.push(...m.problems);
    report.replaceChildren(...lines.map((t) => el("div", { text: t })));
    report.dataset.kind = m.props.length ? "ok" : "error";
    for (const p of m.props) {
      let name = p.name.slice(0, 64), k = 2;
      while (models.some((x) => x.name === name) || customs.some((x) => x.name === name)) name = `${p.name.slice(0, 60)} ${k++}`;
      customs.push({ name, source: "custom", values: p.values, higher: true, lo: "", hi: "" });
    }
    renderObjectives();
  }
  $("pf-csv-parse").addEventListener("click", () => readCsv($("pf-csv-text").value));
  $("pf-csv-file").addEventListener("change", async (ev) => {
    const f = ev.target.files[0];
    if (!f) return;
    if (f.size > 2_000_000) { say($("pf-csv-report"), "File exceeds the 2 MB limit.", "error"); return; }
    $("pf-csv-text").value = await f.text();
    readCsv($("pf-csv-text").value);
  });

  // ---------------------------------------------------------------- run
  const winOf = (o) => {
    const lo = o.lo === "" ? null : Number(o.lo), hi = o.hi === "" ? null : Number(o.hi);
    return lo == null && hi == null ? null : [lo, hi];
  };
  function collect() {
    const objs = [...models.filter((o) => o.on).map((o) => ({ ...o, source: "model" })), ...customs].map((o) => ({ ...o, window: winOf(o) }));
    for (const o of objs) if (o.window && (o.window[0] == null || o.window[1] == null)) return { error: `Target window for ${o.name}: specify both bounds or neither.` };
    return { objs, error: validateObjectives(objs) };
  }
  async function run() {
    const { objs, error } = collect();
    const msg = $("pf-msg");
    if (error) { say(msg, error, "error"); return; }
    say(msg, "Computing", "ok");
    $("pf-run").disabled = true;
    showLoading($("pf-result-state"), "Computing fronts");
    try {
      const res = await authed(() => post(`/projects/${pid}/pareto`, buildRequest(objs)));
      S.objs = objs; S.result = res; S.sel = null; S.active = 0;
      S.x = res.objectives[0]; S.y = res.objectives[1];
      $("pf-result-state").replaceChildren();
      say(msg, "", "ok");
      renderResult();
    } catch (e) {
      $("pf-result-state").replaceChildren();
      $("pf-result").hidden = true;
      say(msg, describeError(e).message, "error");
    } finally { $("pf-run").disabled = false; }
  }
  $("pf-run").addEventListener("click", run);

  // ---------------------------------------------------------------- result
  const cname = (c) => c.label || labelById[c.compound_id] || c.smiles;
  const cByid = () => Object.fromEntries(S.result.compounds.map((c) => [c.compound_id, c]));

  function renderResult() {
    const r = S.result;
    $("pf-result").hidden = false;
    for (const id of ["pf-x", "pf-y"]) {
      const sel = $(id);
      sel.replaceChildren(...r.objectives.map((n) => el("option", { value: n, text: n, selected: n === S[id.slice(3)] })));
    }
    renderSummary(); renderPlot(); renderDetail(); renderTable();
  }

  function renderSummary() {
    const r = S.result;
    $("pf-counts").textContent = `Point-criterion front: ${r.front_point}/${r.n_compounds} (${(100 * r.front_point / r.n_compounds).toFixed(1)}%). Interval-criterion front: ${r.front_interval}/${r.n_compounds} (${(100 * r.front_interval / r.n_compounds).toFixed(1)}%).`;
    const miss = Object.entries(r.missing || {}).filter(([, ids]) => ids.length);
    const unscored = r.compounds.filter((c) => !c.complete);
    $("pf-unscored").replaceChildren(...(unscored.length ? [
      `Excluded, missing values (${unscored.length}): `,
      ...unscored.slice(0, 12).map((c, i) => {
        const names = miss.filter(([, ids]) => ids.includes(c.compound_id)).map(([n]) => n);
        return `${i ? "; " : ""}${cname(c)} (${names.join(", ") || "value"})`;
      }), unscored.length > 12 ? `; ${unscored.length - 12} additional` : ""] : []));
  }
  for (const r of document.querySelectorAll("input[name=pf-mode]")) r.addEventListener("change", () => { S.mode = r.value; renderSummary(); renderPlot(); renderTable(); });
  $("pf-x").addEventListener("change", (ev) => { S.x = ev.target.value; renderPlot(); });
  $("pf-y").addEventListener("change", (ev) => { S.y = ev.target.value; renderPlot(); });
  $("pf-bars").addEventListener("change", (ev) => { S.bars = ev.target.checked; renderPlot(); });

  const objOf = (name) => S.objs.find((o) => o.name === name);
  const axisNote = (name) => { const o = objOf(name); return !o ? name : o.window ? `${name} (target window ${o.window[0]} to ${o.window[1]})` : `${name} (${o.higher ? "maximize" : "minimize"})`; };

  // ---------------------------------------------------------------- plot
  let pts = [];
  function renderPlot(focusId = null) {
    const svg = $("pf-svg");
    const { scored } = plotPoints(S.result.compounds, S.x, S.y);
    const dx = axisDomain(scored, (p) => p.c.values[S.x], S.bars), dy = axisDomain(scored, (p) => p.c.values[S.y], S.bars);
    const sx = scaleLinear(dx, [M.l, W - M.r]), sy = scaleLinear(dy, [H - M.b, M.t]);
    const kids = [];
    for (const t of niceTicks(dx[0], dx[1])) kids.push(sv("line", { class: "pf-grid", x1: sx(t), x2: sx(t), y1: M.t, y2: H - M.b }), sv("text", { x: sx(t), y: H - M.b + 14, "text-anchor": "middle", text: fmtNum(t) }));
    for (const t of niceTicks(dy[0], dy[1])) kids.push(sv("line", { class: "pf-grid", x1: M.l, x2: W - M.r, y1: sy(t), y2: sy(t) }), sv("text", { x: M.l - 6, y: sy(t) + 4, "text-anchor": "end", text: fmtNum(t) }));
    const wx = objOf(S.x)?.window, wy = objOf(S.y)?.window;
    if (wx) kids.unshift(sv("rect", { class: "pf-win", x: Math.max(M.l, sx(wx[0])), width: Math.max(0, Math.min(W - M.r, sx(wx[1])) - Math.max(M.l, sx(wx[0]))), y: M.t, height: H - M.b - M.t }));
    if (wy) kids.unshift(sv("rect", { class: "pf-win", x: M.l, width: W - M.r - M.l, y: Math.max(M.t, sy(wy[1])), height: Math.max(0, Math.min(H - M.b, sy(wy[0])) - Math.max(M.t, sy(wy[1]))) }));
    kids.push(sv("line", { class: "pf-axis", x1: M.l, x2: W - M.r, y1: H - M.b, y2: H - M.b }), sv("line", { class: "pf-axis", x1: M.l, x2: M.l, y1: M.t, y2: H - M.b }),
      sv("text", { x: (M.l + W - M.r) / 2, y: H - 6, "text-anchor": "middle", text: axisNote(S.x) }),
      sv("text", { x: 12, y: (M.t + H - M.b) / 2, "text-anchor": "middle", transform: `rotate(-90 12 ${(M.t + H - M.b) / 2})`, text: axisNote(S.y) }));
    pts = scored.map((p) => ({ ...p, px: sx(p.x), py: sy(p.y) }));
    if (S.bars) for (const p of pts) {
      const vx = p.c.values[S.x], vy = p.c.values[S.y];
      if (vx.low != null && vx.high != null) kids.push(sv("line", { class: "pf-bar", x1: sx(vx.low), x2: sx(vx.high), y1: p.py, y2: p.py }));
      if (vy.low != null && vy.high != null) kids.push(sv("line", { class: "pf-bar", x1: p.px, x2: p.px, y1: sy(vy.low), y2: sy(vy.high) }));
    }
    if (S.active >= pts.length) S.active = 0;
    pts.forEach((p, i) => {
      const cls = frontClass(p.c);
      kids.push(sv("circle", {
        class: `pf-pt ${cls}${onFront(p.c, S.mode) ? "" : " off"}${p.c.compound_id === S.sel ? " sel" : ""}`, cx: p.px, cy: p.py, r: onFront(p.c, S.mode) ? 6 : 4.5,
        role: "button", tabindex: i === S.active ? 0 : -1, "data-compound": p.c.compound_id, "data-class": cls,
        "aria-label": `${cname(p.c)}, ${S.x} ${fmtNum(p.x)}, ${S.y} ${fmtNum(p.y)}, ${CLASS_TEXT[cls]}`,
        onmouseenter: () => showTip(p), onmouseleave: hideTip, onfocus: () => { S.active = i; showTip(p); }, onblur: hideTip, onclick: () => select(p.c.compound_id),
      }));
    });
    svg.replaceChildren(...kids);
    if (!pts.length) svg.append(sv("text", { x: W / 2, y: H / 2, "text-anchor": "middle", text: "Insufficient data for the selected axes." }));
    if (focusId) svg.querySelector(`[data-compound="${CSS.escape(focusId)}"]`)?.focus();
  }
  $("pf-svg").addEventListener("keydown", (ev) => {
    const dir = { ArrowRight: "right", ArrowLeft: "left", ArrowUp: "up", ArrowDown: "down" }[ev.key];
    const i = pts.findIndex((p) => p.c.compound_id === ev.target.getAttribute?.("data-compound"));
    if (i < 0) return;
    if (dir) {
      ev.preventDefault();
      const j = neighbor(pts, i, dir);
      S.active = j;
      $("pf-svg").querySelectorAll(".pf-pt").forEach((n, k) => n.setAttribute("tabindex", k === j ? "0" : "-1"));
      $("pf-svg").querySelectorAll(".pf-pt")[j].focus();
    } else if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(pts[i].c.compound_id); }
  });
  $("pf-key").replaceChildren(...Object.entries(CLASS_TEXT).map(([k, t]) => el("li", {}, el("span", { class: `pf-sw ${k}` }), t)));

  function showTip(p) {
    const tip = $("pf-tip"), c = p.c;
    tip.replaceChildren(el("b", { text: cname(c) }), el("div", { text: CLASS_TEXT[frontClass(c)] }),
      ...S.result.objectives.map((n) => el("div", { text: `${n}: ${fmtValue(c.values[n]) || "no value"}` })),
      el("div", { text: `Dominating compounds: ${dominators(c, S.mode)} (${S.mode === "interval" ? "interval" : "point"} criterion)` }));
    tip.hidden = false;
    tip.style.left = `${Math.min(p.px / W * 100, 62)}%`;
    tip.style.top = `${Math.min(p.py / H * 100 + 3, 70)}%`;
  }
  const hideTip = () => { $("pf-tip").hidden = true; };

  // ---------------------------------------------------------------- selection and detail
  let viewer = null, shownId = null;
  function select(id) {
    S.sel = id;
    renderPlot(id); renderDetail(); renderTable(); renderStructure(id);
  }
  function renderStructure(id) {
    const c = cByid()[id], src = compounds.find((x) => x.id === id);
    if (!c || !src) return;
    shownId = id;
    $("pf-stage").hidden = false;
    viewer = viewer || new SharedViewer($("pf-viewer"));
    $("pf-viewer-msg").textContent = "";
    authed(() => get(`/projects/${pid}/compounds/${id}/conformer`)).then((r) => { if (shownId === id) viewer.showMolblock(r.molblock); })
      .catch((e) => { if (shownId === id) $("pf-viewer-msg").textContent = `3D unavailable: ${describeError(e).message}`; });
    fillUncertainty($("pf-unc"), { pid, cid: id, preds: src.predictions, cards: cardOf, label: titleOf, isCurrent: () => shownId === id });
  }
  function renderDetail() {
    const host = $("pf-detail");
    const c = S.sel && cByid()[S.sel];
    if (!c) { host.replaceChildren(); return; }
    const src = compounds.find((x) => x.id === c.compound_id);
    const modelEp = S.objs.find((o) => o.source === "model" && src?.predictions.some((p) => p.prediction.endpoint === o.endpoint))?.endpoint
      || src?.predictions[0]?.prediction.endpoint;
    host.replaceChildren(
      el("img", { class: "mol big", src: depictionUrl(pid, c.compound_id), alt: `2D structure of ${cname(c)}` }),
      el("h3", { class: "mt8", text: cname(c) }),
      el("p", { class: "legend mono", text: c.smiles }),
      el("p", { text: `${CLASS_TEXT[frontClass(c)]}. Dominating compounds: ${c.dominated_by_point} (point criterion), ${c.dominated_by_interval} (interval criterion).` }),
      el("div", { class: "kv" }, ...S.result.objectives.flatMap((n) => [el("span", { text: n }), el("span", { class: "mono", text: fmtValue(c.values[n]) || "n/a" })])),
      modelEp ? el("p", { class: "mt8" }, el("a", { href: `compound.html?p=${pid}&c=${c.compound_id}&e=${encodeURIComponent(modelEp)}`, text: `Uncertainty analysis: ${(models.find((m) => m.endpoint === modelEp) || {}).title || modelEp}` })) : null);
  }

  // ---------------------------------------------------------------- table
  function renderTable() {
    const r = S.result, names = r.objectives;
    const rows = tableRows(r, names, S);
    const th = (key, text) => el("th", { scope: "col", "aria-sort": S.sortKey === key ? (S.sortDir === "asc" ? "ascending" : "descending") : "none" },
      el("button", { class: "pf-th", type: "button", "data-sort": key, text, onclick: () => { S.sortDir = S.sortKey === key && S.sortDir === "asc" ? "desc" : "asc"; S.sortKey = key; renderTable(); } }));
    $("pf-thead").replaceChildren(el("tr", {}, th("label", "Compound"), th("front", "Status"), th("dominators", "Dominating compounds"), ...names.map((n) => th(n, n))));
    $("pf-tbody").replaceChildren(...rows.map((c) => el("tr", { "data-row": c.compound_id, class: c.compound_id === S.sel ? "pf-sel" : false },
      el("td", {}, el("button", { class: "pf-cell", type: "button", text: cname(c), onclick: () => select(c.compound_id) })),
      el("td", { text: c.complete ? CLASS_TEXT[frontClass(c)] : "n/a" }),
      el("td", { class: "mono", text: c.complete ? String(dominators(c, S.mode)) : "" }),
      ...names.map((n) => el("td", { class: "mono", text: fmtValue(c.values?.[n]) })))));
    $("pf-rowcount").textContent = `${rows.length}/${r.compounds.length} compounds`;
  }
  $("pf-search").addEventListener("input", (ev) => { S.query = ev.target.value; renderTable(); });
  $("pf-front-only").addEventListener("change", (ev) => { S.frontOnly = ev.target.checked; renderTable(); });
  $("pf-export").addEventListener("click", () => {
    const rows = tableRows(S.result, S.result.objectives, S);
    saveBlob(new Blob([tableCsv(rows.map((c) => ({ ...c, label: cname(c) })), S.result.objectives, S.mode)], { type: "text/csv" }), "metis_pareto.csv");
  });

  renderObjectives();
}
