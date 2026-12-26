// Projects list and the project table with the ranking panel. All data comes from the API (see docs/WEB_WIRING.md).
import { el, qsId, renderChrome, showCredits, showEmpty, showError, showLoading, stateBox, say, confirmDialog, askName, fmtDate } from "./chrome.js";
import { authed, del, depictionUrl, describeError, get, patch, post, put, requireSession } from "./api.js";
import { SharedViewer } from "./viewer.js";
import { fillUncertainty } from "./ucards.js";
import { describeEndpoint } from "./endpoints.js";
import { cellText, limitText, num } from "./format.js";

const $ = (id) => document.getElementById(id);
const user = await requireSession();
renderChrome({ current: "app.html", crumb: "Projects", user });
const pid = qsId("p");

if (!pid) projectsList(); else projectTable(pid);

// =============================================================== projects list
async function projectsList() {
  $("projects-view").hidden = false;
  const host = $("plist");
  async function load() {
    showLoading(host, "Loading projects");
    let data;
    try { data = await authed(() => get("/projects")); } catch (e) { return showError(host, e, load); }
    if (!data.projects.length) return showEmpty(host, "No projects yet. Name one above to start.");
    host.replaceChildren(el("ul", { class: "plain-list", "data-testid": "project-list" }, data.projects.map((p) =>
      el("li", { class: "inline", "data-project": p.id },
        el("a", { href: `app.html?p=${p.id}`, class: "proj-link", text: p.name }),
        el("span", { class: "chip", text: `${p.compound_count} of ${p.max_compounds || 500} compounds` }),
        el("span", { class: "legend", text: `created ${fmtDate(p.created_at)}` }),
        el("button", { class: "btn small", type: "button", "aria-label": `Rename project ${p.name}`, text: "Rename", onclick: async () => {
          const name = await askName({ title: "Rename project", label: "Project name", value: p.name, okLabel: "Rename" });
          if (!name || name === p.name) return;
          try { await authed(() => patch(`/projects/${p.id}`, { name })); await load(); } catch (e) { showError(host, e, load); }
        } }),
        el("button", { class: "btn small", type: "button", "aria-label": `Delete project ${p.name}`, text: "Delete", onclick: async () => {
          const ok = await confirmDialog({ title: "Delete project", body: `Delete "${p.name}" with all its compounds, predictions and measurements? This cannot be undone.`, okLabel: "Delete project" });
          if (!ok) return;
          try { await authed(() => del(`/projects/${p.id}`)); await load(); } catch (e) { showError(host, e, load); }
        } })))));
  }
  $("new-project").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("np-msg"), name = $("np-name").value.trim();
    if (!name) { say(msg, "Enter a project name.", "error"); return; }
    try {
      const p = await authed(() => post("/projects", { name }));
      location.assign(`app.html?p=${p.id}`);
    } catch (e) { say(msg, describeError(e).message, "error"); }
  });
  await load();
}

// =============================================================== project table
async function projectTable(projectId) {
  const pageState = $("page-state");
  showLoading(pageState, "Loading project");
  let project, models, saved;
  try {
    [project, models] = await authed(() => Promise.all([get(`/projects/${projectId}`), get("/models")]));
    saved = await authed(() => get(`/projects/${projectId}/ranking`));
  } catch (e) {
    return showError(pageState, e, () => location.reload());
  }
  pageState.replaceChildren();
  $("project-view").hidden = false;
  $("pname").textContent = project.name;
  document.title = `${project.name} | Metis`;
  $("lnk-add").href = `add.html?p=${projectId}`;
  $("lnk-export").href = `report.html?p=${projectId}`;
  $("lnk-pareto").href = `pareto.html?p=${projectId}`;
  $("st-add").href = `add.html?p=${projectId}`; $("st-pred").href = `add.html?p=${projectId}#predict`; $("st-export").href = `report.html?p=${projectId}`;
  document.querySelector(".crumb").textContent = `Projects / ${project.name}`;
  $("rename-project").addEventListener("click", async () => {
    const name = await askName({ title: "Rename project", label: "Project name", value: project.name, okLabel: "Rename" });
    if (!name || name === project.name) return;
    try {
      const res = await authed(() => patch(`/projects/${projectId}`, { name }));
      project.name = (res && typeof res.name === "string" && res.name) || name;
      $("pname").textContent = project.name;
      document.title = `${project.name} | Metis`;
      document.querySelector(".crumb").textContent = `Projects / ${project.name}`;
      say($("rank-msg"), `Project renamed to "${project.name}".`, "ok");
    } catch (e) { showError(pageState, e); }
  });
  $("del-project").addEventListener("click", async () => {
    const ok = await confirmDialog({ title: "Delete project", body: `Delete "${project.name}" with all its compounds, predictions and measurements? This cannot be undone.`, okLabel: "Delete project" });
    if (!ok) return;
    try { await authed(() => del(`/projects/${projectId}`)); location.assign("app.html"); } catch (e) { showError(pageState, e); }
  });

  const cards = Object.fromEntries(models.models.map((m) => [m.endpoint, m]));
  const compounds = project.compounds;
  const stateHost = $("ptable-state");
  if (!compounds.length) {
    showEmpty(stateHost, "This project has no compounds yet.");
    stateHost.append(el("p", {}, el("a", { class: "btn primary", href: `add.html?p=${projectId}`, text: "Add compounds" })));
    $("chips").replaceChildren(el("span", { class: "chip", text: `0 of ${project.max_compounds || 500} compounds` }));
    return;
  }
  $("ptable-row").hidden = false;
  const eps = [...new Set(compounds.flatMap((c) => c.predictions.map((x) => x.prediction.endpoint)))].sort();
  const predOf = (c, e) => c.predictions.find((x) => x.prediction.endpoint === e);
  if (!eps.length) {
    stateHost.replaceChildren(stateBox("empty", "No predictions yet. Run predictions to fill the table and enable ranking."),
      el("p", {}, el("a", { class: "btn primary", href: `add.html?p=${projectId}#predict`, text: "Run predictions" })));
  }

  const viewer = new SharedViewer($("viewer"));
  let ranking = null;     // {compound_id -> ranked entry}
  let stale = false;
  let rankedLam = 0.25;  // lambda the current ranking was computed with
  let selected = compounds[0].id;
  const cfg = { lam: 0.25, rows: {} };  // rows[endpoint] = {weight, higher, tmin, tmax, excl}

  // ---- ranking panel ----
  const saveCfg = saved.persisted ? saved.config : null;
  for (const e of eps) {
    const w = saveCfg?.weights.find((x) => x.endpoint === e), l = saveCfg?.limits.find((x) => x.endpoint === e);
    cfg.rows[e] = { weight: w ? w.weight : 1, higher: w ? w.higher_is_better : (typeof cards[e]?.higher_is_better === "boolean" ? cards[e].higher_is_better : true),
      tmin: w?.target_min ?? null, tmax: w?.target_max ?? null, excl: !!l };
  }
  if (saveCfg) cfg.lam = saveCfg.lam;
  const label = (e) => describeEndpoint(cards[e] || { endpoint: e }).title;
  const defRange = (e) => cards[e]?.default_range ?? null;

  const lam = $("lam");
  const lamText = () => {
    const c = Math.round(cfg.lam * 100);
    $("lamv").textContent = `${c}%`; $("propv").textContent = `${100 - c}%`;
    $("b-prop").style.width = `${100 - c}%`; $("b-conf").style.width = `${c}%`;
  };
  lam.value = String(Math.round(cfg.lam * 100)); lamText();
  lam.addEventListener("input", () => { cfg.lam = Number(lam.value) / 100; lamText(); dirty(); });

  const wbox = $("weights");
  for (const [i, e] of eps.entries()) {
    const r = cfg.rows[e], dr = defRange(e), unit = cards[e]?.units;
    const bind = (id, key, conv) => (ev) => { r[key] = conv(ev.target); dirty(); };
    wbox.append(el("div", { class: "prop-row", role: "group", "aria-label": label(e), "data-endpoint": e },
      el("span", { class: "prop-name" }, el("span", { class: `swatch seg-${i}` }), el("a", { href: `model.html?e=${encodeURIComponent(e)}`, text: label(e) }), unit ? el("small", { class: "muted", text: unit }) : null),
      el("input", { id: `w-${e}`, class: "num", type: "number", min: 0, max: 10, step: 1, value: r.weight, "data-weight": e, "aria-label": `Weight for ${label(e)}`, oninput: bind("", "weight", (t) => Math.min(10, Math.max(0, Number(t.value) || 0))) }),
      el("select", { id: `dir-${e}`, "data-direction": e, "aria-label": `Better when ${label(e)} is`, onchange: (ev) => { r.higher = ev.target.value === "higher"; dirty(); } },
        el("option", { value: "higher", text: "\u2191", selected: r.higher, title: "higher" }), el("option", { value: "lower", text: "\u2193", selected: !r.higher, title: "lower" })),
      el("span", { class: "prop-range" },
        el("span", { class: "muted", text: "Range" }),
        el("input", { id: `tmin-${e}`, class: "num", type: "number", step: "any", "data-tmin": e, "aria-label": `Range minimum for ${label(e)}`, value: r.tmin ?? (dr ? dr[0] : ""), oninput: dirty }),
        el("span", { class: "muted", text: "\u2013" }),
        el("input", { id: `tmax-${e}`, class: "num", type: "number", step: "any", "data-tmax": e, "aria-label": `Range maximum for ${label(e)}`, value: r.tmax ?? (dr ? dr[1] : ""), oninput: dirty }),
        dr ? el("button", { class: "icon-btn", type: "button", text: "\u21ba", title: `Default ${dr[0]} to ${dr[1]}`, "aria-label": `Reset range for ${label(e)} to the model default (${dr[0]} to ${dr[1]})`,
          onclick: () => { $(`tmin-${e}`).value = dr[0]; $(`tmax-${e}`).value = dr[1]; dirty(); } }) : null,
        el("label", { class: "excl", title: "Compounds on the wrong side of this range are ranked last" },
          el("input", { type: "checkbox", checked: r.excl, "data-exclude": e, onchange: (ev) => { r.excl = ev.target.checked; dirty(); } }), "Exclude"))));
  }
  if (!eps.length) { $("rank-save").disabled = true; say($("rank-msg"), "Run predictions first", "ok"); }

  // An untouched or default range is sent as null/null so the model's current default applies (decision 0002).
  function readRange(e) {
    const a = num($(`tmin-${e}`).value), b = num($(`tmax-${e}`).value), dr = defRange(e);
    if (a == null || b == null || (dr && a === dr[0] && b === dr[1])) return [null, null];
    return [a, b];
  }
  function buildConfig() {
    const weights = eps.map((e) => {
      const r = cfg.rows[e], [tmin, tmax] = readRange(e);
      const out = { endpoint: e, weight: r.weight, higher_is_better: r.higher };
      if (tmin != null) { out.target_min = tmin; out.target_max = tmax; }
      return out;
    });
    const limits = eps.filter((e) => cfg.rows[e].excl).map((e) => {
      const r = cfg.rows[e], dr = defRange(e);
      const lo = num($(`tmin-${e}`).value) ?? dr?.[0] ?? null, hi = num($(`tmax-${e}`).value) ?? dr?.[1] ?? null;
      return r.higher ? { endpoint: e, min: lo, max: null, use_unfavorable_bound: false } : { endpoint: e, min: null, max: hi, use_unfavorable_bound: false };
    });
    return { weights, limits, lam: cfg.lam };
  }

  function dirty() { say($("rank-msg"), "Changed", "ok"); }

  async function rank() {
    const msg = $("rank-msg");
    say(msg, "Ranking...", "ok");
    $("rank-save").disabled = true;
    try {
      const res = await authed(() => put(`/projects/${projectId}/ranking`, buildConfig()));
      ranking = Object.fromEntries(res.ranking.map((x) => [x.compound_id, x]));
      stale = !!res.stale_model_version;
      rankedLam = cfg.lam;
      say(msg, "Ranked", "ok");
      if ($("history").open) loadHistory();
    } catch (e) {
      const d = describeError(e);
      say(msg, d.message, "error");
    } finally { $("rank-save").disabled = false; }
    renderRows();
  }
  $("rank-save").addEventListener("click", rank);

  async function loadHistory() {
    const box = $("history-list");
    try {
      const { runs } = await authed(() => get(`/projects/${projectId}/rankings`));
      $("history").querySelector("summary").textContent = runs.length ? `History (${runs.length})` : "History";
      box.replaceChildren(...runs.map((r) => el("details", { class: "run", "data-run": r.id },
        el("summary", {}, new Date(r.created_at).toLocaleString(), el("span", { class: "muted", text: `  \u00b7  confidence ${Math.round(r.config.lam * 100)}%` })),
        el("table", { class: "subtable" }, el("tbody", {}, [...r.results].sort((a, b) => a.blended_rank - b.blended_rank).map((x) =>
          el("tr", {}, el("td", { class: "mono", text: `#${x.blended_rank}` }), el("td", { text: x.label || "-" }), el("td", { class: "mono", text: x.blended_score.toFixed(2) }))))))));
    } catch (e) { box.replaceChildren(el("span", { class: "legend", text: describeError(e).message })); }
  }
  $("history").addEventListener("toggle", () => { if ($("history").open) loadHistory(); });

  // ---- table ----
  const thead = $("thead");
  thead.append(el("tr", {},
    el("th", { scope: "col", text: "Rank" }),
    el("th", { scope: "col", text: "Structure" }),
    el("th", { scope: "col" }, "Score", el("div", { class: "legend-key", "aria-hidden": "true" },
      eps.map((e, i) => el("span", {}, el("i", { class: `swatch seg-${i}` }), label(e))),
      el("span", {}, el("i", { class: "swatch ghost" }), "lost to low confidence"))),
    eps.map((e) => el("th", { scope: "col" }, el("a", { href: `model.html?e=${encodeURIComponent(e)}`, text: label(e) }), el("small", { text: cards[e]?.units || "" }))),
    el("th", { scope: "col" }, "Measured", el("small", { text: "your assay values" }))));

  showCredits($("data-credit"), eps.map((e) => cards[e]));
  const seg = (cls, frac, title) => { const n = el("i", { class: cls, title }); n.style.width = `${(frac * 100).toFixed(2)}%`; return n; };
  function scoreCell(r) {
    if (!r) return el("td", { class: "score" }, "-");
    const segs = [];
    for (const b of r.breakdown) {
      const i = eps.indexOf(b.endpoint), got = b.blended_property_part + b.blended_confidence_part, lost = rankedLam * b.weight_share * (1 - b.confidence);
      segs.push(seg(`seg-${i}`, got, `${b.endpoint} ${got.toFixed(2)}`));
      if (lost > 0.0005) segs.push(seg(`ghost seg-${i}`, lost, `${b.endpoint} ${lost.toFixed(2)} discounted for low confidence`));
    }
    return el("td", { class: "score", "data-testid": "score" }, el("div", { class: "sbar", role: "img", "aria-label": `Score ${r.blended_score.toFixed(2)}` }, segs), el("span", { class: "mono", text: r.blended_score.toFixed(2) }));
  }
  const name = (c) => c.label || `Compound ${compounds.indexOf(c) + 1}`;

  let shownToken = 0;
  async function showCompound(id, focus) {  // focus: "row" | "btn" | undefined
    selected = id;
    const token = ++shownToken;
    const c = compounds.find((x) => x.id === id);
    $("dock-h").textContent = name(c);
    $("wd-smiles").textContent = c.canonical_smiles;
    $("dock2d").replaceChildren(el("img", { class: "mol big", src: depictionUrl(projectId, c.id), alt: `2D structure of ${name(c)}` }));
    renderRows(false);
    const row = document.querySelector(`tr[data-compound="${id}"]`);
    if (focus) (focus === "btn" ? row?.querySelector("button") : row)?.focus({ preventScroll: true });
    const cap = $("viewer-msg");
    cap.textContent = "";
    const conf = authed(() => get(`/projects/${projectId}/compounds/${c.id}/conformer`)).then((r) => {
      if (token === shownToken) viewer.showMolblock(r.molblock);
    }).catch((e) => { if (token === shownToken) cap.textContent = `3D unavailable: ${describeError(e).message}`; });
    uncertaintyPane(c, token);
    await conf;
  }

  function uncertaintyPane(c, token) {
    fillUncertainty($("uncert"), { pid: projectId, cid: c.id, preds: eps.map((e) => predOf(c, e)).filter(Boolean), cards, label, isCurrent: () => token === shownToken });
  }

  function renderRows(rebuild = true) {
    const order = compounds.slice();
    if (ranking) order.sort((a, b) => (ranking[a.id]?.blended_rank ?? 1e9) - (ranking[b.id]?.blended_rank ?? 1e9));
    const tbody = $("tbody");
    tbody.replaceChildren();
    for (const c of order) {
      const r = ranking?.[c.id];
      const tr = el("tr", { class: "sel-row", tabindex: 0, "aria-selected": String(c.id === selected), "data-compound": c.id,
        onclick: (ev) => { if (!ev.target.closest("a,button,input,select")) showCompound(c.id, "row"); },
        onkeydown: (ev) => { if ((ev.key === "Enter" || ev.key === " ") && ev.target === tr) { ev.preventDefault(); showCompound(c.id, "row"); } } });
      const delta = r ? r.property_rank - r.blended_rank : 0;
      tr.append(el("td", { class: "nowrap", "data-testid": "rank" },
        el("span", { class: "rk", text: r ? String(r.blended_rank) : "-" }),
        delta ? el("span", { class: `delta ${delta > 0 ? "up" : "down"}`, title: `By value alone: ${r.property_rank}`, text: `${delta > 0 ? "\u25b2" : "\u25bc"}${Math.abs(delta)}` }) : null,
        r && !r.passes_limits ? el("span", { class: "limit-note", "data-testid": "fail", text: "fail" }) : null,
        r && !r.passes_limits ? r.limit_failures.map((f) => el("span", { class: "limit-note", text: f.note })) : null));
      tr.append(el("td", {}, el("div", { class: "molcell nowrap-row" },
        el("img", { class: "mol", src: depictionUrl(projectId, c.id), alt: `2D structure of ${name(c)}` }),
        el("div", { class: "stackcol" },
          el("span", { class: "chip", text: name(c) }),
          el("button", { class: "btn small", type: "button", "aria-label": `Show 3D structure of ${name(c)}`, onclick: () => showCompound(c.id, "btn"), text: "3D" }),
          el("button", { class: "btn small", type: "button", "data-delete-compound": c.id, "aria-label": `Delete ${name(c)}`, onclick: () => deleteCompound(c), text: "Delete" })))));
      tr.append(scoreCell(r));
      for (const e of eps) {
        const entry = predOf(c, e);
        if (!entry) { tr.append(el("td", { "data-missing": e, class: "muted", text: "not predicted" })); continue; }
        const p = entry.prediction, t = cellText(p);
        const lim = cfg.rows[e]?.excl ? (cfg.rows[e].higher ? { min: num($(`tmin-${e}`).value) ?? defRange(e)?.[0], max: null } : { min: null, max: num($(`tmax-${e}`).value) ?? defRange(e)?.[1] }) : null;
        tr.append(el("td", { "data-pred": e, "data-n": p.ensemble_n, "data-coverage": p.coverage, "data-sample-size": p.sample_size },
          el("div", { class: "val" },
            el("a", { href: `compound.html?p=${projectId}&c=${c.id}&e=${encodeURIComponent(e)}`, class: "mono", "aria-label": `${label(e)} for ${name(c)}: ${t.main}. Open uncertainty panel`, text: t.main }),
            el("span", { class: "conf", text: t.sub })),
          r && r.limit_failures.some((f) => f.endpoint === e) && lim ? el("span", { class: "limit-note", text: limitText(lim) }) : null,
          r && r.stale_endpoints.includes(e) ? el("span", { class: "limit-note", "data-testid": "stale-cell", text: "older model version" }) : null));
      }
      tr.append(measuredCell(c));
      tbody.append(tr);
    }
    const nfail = ranking ? Object.values(ranking).filter((r) => !r.passes_limits).length : 0;
    chips(nfail);
  }

  async function deleteCompound(c) {
    const ok = await confirmDialog({ title: "Delete compound", body: `Delete ${name(c)} (${c.canonical_smiles}) with its predictions and measurements? This cannot be undone.`, okLabel: "Delete compound" });
    if (!ok) return;
    try { await authed(() => del(`/projects/${projectId}/compounds/${c.id}`)); location.reload(); } catch (e) { say($("rank-msg"), describeError(e).message, "error"); }
  }
  async function deleteMeasurement(c, m) {
    const ok = await confirmDialog({ title: "Delete measurement", body: `Delete the measured ${m.endpoint} value ${m.value}${m.unit ? " " + m.unit : ""} for ${name(c)}? This cannot be undone.`, okLabel: "Delete measurement" });
    if (!ok) return;
    try { await authed(() => del(`/projects/${projectId}/measurements/${m.id}`)); location.reload(); } catch (e) { say($("rank-msg"), describeError(e).message, "error"); }
  }

  function measuredCell(c) {
    const endpoints = Object.keys(cards);
    return el("td", {},
      c.measurements.map((m) => el("div", { class: "legend mono", "data-measured": m.endpoint },
        `${m.endpoint}: ${m.value}${m.unit ? " " + m.unit : ""} (measured) `,
        m.id ? el("button", { class: "btn small", type: "button", "data-delete-measurement": m.id, "aria-label": `Delete measured ${m.endpoint} value for ${name(c)}`, onclick: () => deleteMeasurement(c, m), text: "Delete" }) : null)),
      endpoints.length ? el("form", { class: "inline meas-form", method: "post", action: "#js-required", onsubmit: async (ev) => {
        ev.preventDefault();
        const f = ev.currentTarget, v = num(f.elements.value.value);
        if (v == null) { f.elements.value.focus(); return; }
        try {
          await authed(() => post(`/projects/${projectId}/measurements`, { compound_id: c.id, endpoint: f.elements.endpoint.value, value: v }));
          location.reload();
        } catch (e) { f.querySelector(".field-error")?.remove(); f.append(el("span", { class: "field-error", role: "alert", text: describeError(e).message })); }
      } },
        el("label", { class: "sr", for: `me-${c.id}`, text: `Measured endpoint for ${name(c)}` }),
        el("select", { id: `me-${c.id}`, name: "endpoint" }, endpoints.map((e) => el("option", { value: e, text: e }))),
        el("label", { class: "sr", for: `mv-${c.id}`, text: `Measured value for ${name(c)}` }),
        el("input", { id: `mv-${c.id}`, name: "value", class: "num", type: "text", inputmode: "decimal", placeholder: "value" }),
        el("button", { class: "btn small", type: "submit", text: "Add" })) : null);
  }

  function chips(nfail = 0) {
    const nodes = [el("span", { class: "chip", text: `${compounds.length} of ${project.max_compounds || 500} compounds` })];
    const ns = [...new Set(compounds.flatMap((c) => c.predictions.map((x) => x.prediction.ensemble_n)))].sort((a, b) => a - b);
    if (ns.length) nodes.push(el("span", { class: "chip", text: `Ensemble N = ${ns.join(", ")}` }));
    if (ranking) nodes.push(el("span", { class: "chip", "data-testid": "nfail", text: `${nfail} excluded` }));
    if (stale) nodes.push(el("span", { class: "chip stale-flag", "data-testid": "stale", role: "status", text: "Some predictions come from an older model version. Re-run predictions before relying on this ranking." }));
    $("chips").replaceChildren(...nodes);
    const done = { compounds: compounds.length > 0, predict: eps.length > 0, rank: !!ranking };
    const cur = ["compounds", "predict", "rank"].find((k) => !done[k]) || "export";
    for (const li of $("steps").children) li.dataset.state = done[li.dataset.step] ? "done" : li.dataset.step === cur ? "current" : "todo";
  }

  for (const b of document.querySelectorAll("[data-style]")) b.addEventListener("click", () => {
    viewer.setMode(b.dataset.style);
    for (const x of document.querySelectorAll("[data-style]")) x.setAttribute("aria-pressed", String(x === b));
  });
  renderRows();
  await showCompound(selected, false);
  if (eps.length) await rank();
}
