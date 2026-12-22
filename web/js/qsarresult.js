// Result view of a QSAR job (numbers, charts, curation, warnings) and the predictions table.
import { el, say, stateBox } from "./chrome.js";
import { API_BASE, authed, describeError, get } from "./api.js";
import { fixed, modelsPanel, parityPanel } from "./qsarcharts.js";

const $ = (id) => document.getElementById(id);
const f3 = (v) => fixed(v, 3);
const pct = (v) => `${Math.round(Number(v) * 100)}%`;
const WARNING_ROWS = {
  small_test: ["Test compounds, below 30", String],
  y_random_high: ["Y-randomized R2 maximum, above 0.2", fixed],
  coverage_low: ["Interval coverage / nominal", ([a, b]) => `${pct(a)} / ${pct(b)}`],
  mostly_outside: ["Test compounds outside / inside domain", ([a, b]) => `${a} / ${b}`],
  noisy_replicates: ["Structures with replicate range above 1 log unit", String],
  odd_range: ["Converted values, minimum to maximum", ([a, b]) => `${fixed(a)} to ${fixed(b)}`],
  fetch_truncated: ["ChEMBL records used, download limit reached", String],
};

const table = (label, head, rows, id) => el("div", { class: "tablewrap", role: "region", "aria-label": label, tabindex: "0" },
  el("table", { id }, el("thead", {}, el("tr", {}, head.map((h) => el("th", { scope: "col", text: h })))),
    el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => (i ? el("td", { class: "mono", text: String(c) }) : el("th", { scope: "row", text: String(c) }))))))));

function metricRows(r) {
  const m = r.metrics || {};
  return [["Test RMSE", f3(m.rmse)], ["Baseline RMSE", f3(m.baseline_rmse)], ["Test R2", f3(m.r2)],
    ...(m.y_random_r2 != null ? [["Y-randomized R2", f3(m.y_random_r2)]] : []),
    ["Training compounds", String(r.n_train)], ["Test compounds", String(r.n_test)], ["Coverage", pct(r.coverage)], ["Domain similarity threshold", fixed(r.domain_threshold)]];
}

function warningItems(warnings) {
  return (warnings || []).filter((w) => w && WARNING_ROWS[w.code]).map((w) => {
    const [label, fmt] = WARNING_ROWS[w.code];
    return el("li", { "data-code": w.code, text: `${label}: ${fmt(w.value)}` });
  });
}

async function fillCharts(slot, id) {
  try {
    const data = await authed(() => get(`/qsar/jobs/${encodeURIComponent(id)}/data`));
    slot.replaceChildren(
      ...(data.test.length ? [el("h3", { text: "Parity" }), parityPanel(data.test)] : []),
      ...(data.models.length ? [el("h3", { text: "Models" }), modelsPanel(data.models)] : []));
  } catch (e) {
    slot.replaceChildren(stateBox("error", describeError(e).message, { retry: () => fillCharts(slot, id) }));
  }
}

function showFailed(j) {
  say($("job-status"), "State: failed.");
  $("job-result").replaceChildren(el("div", { class: "state state-error", id: "job-failed", "data-state": "error", role: "alert" },
    el("b", { text: "This job failed." }), " ", el("span", { text: j.error || "No further detail was given." }),
    j.error_code ? el("span", { class: "mono", text: ` (${j.error_code})` }) : null));
  $("predict-panel").hidden = true;
}

export function showJob(j) {
  if (j.state === "failed") return showFailed(j);
  const r = j.result || {}, m = r.metrics || {}, beats = r.beats_baseline === true;
  const slot = el("div", { id: "qr-charts" }), warnings = warningItems(r.warnings);
  const metrics = table("Test-set metrics", ["Measure", "Value"], metricRows(r), "metrics-table");
  metrics.querySelector("table").dataset.beats = String(beats);
  const kids = [
    r.attribution ? el("p", { class: "attribution note-box", "data-testid": "attribution", text: r.attribution }) : null,
    el("h3", { text: "Test set" }),
    beats ? null : el("p", { class: "qr-flag mono", "data-testid": "no-beat", text: `Model RMSE ${f3(m.rmse)} >= baseline RMSE ${f3(m.baseline_rmse)}` }),
    metrics, slot,
    r.curation?.length ? [el("h3", { text: "Curation" }), table("Rows removed at each curation step", ["Step", "Rows removed"], r.curation.map((c) => [c.step, c.removed]), "curation-table")] : null,
    warnings.length ? [el("h3", { text: "Warnings" }), el("ul", { id: "warnings", class: "loglist" }, warnings)] : null,
    el("p", { class: "mt8" }, el("a", { id: "report-link", href: `${API_BASE}/qsar/jobs/${encodeURIComponent(j.id)}/report.md`, text: "Download report.md", download: "report.md" })),
  ];
  $("job-result").replaceChildren(...kids.flat().filter(Boolean));
  fillCharts(slot, j.id);
  $("predict-panel").hidden = false;
  $("smiles-in").disabled = !beats; $("predict-btn").disabled = !beats;
  say($("predict-msg"), beats ? "" : "Predictions disabled");
}

function predictionRow(p) {
  const inD = p.in_domain === true, dom = inD ? "in" : "out";
  return el("tr", { class: inD ? "" : "ood", "data-domain": dom },
    el("td", { class: "mono smi", text: p.canonical || p.smiles }),
    el("td", { class: "mono nowrap", text: p.prediction == null ? "n/a" : fixed(p.prediction) }),
    el("td", { class: "mono nowrap", text: p.lower == null ? "n/a" : `${fixed(p.lower)} to ${fixed(p.upper)}` }),
    el("td", {}, el("span", { class: `dom ${inD ? "dom-in" : "dom-out"}`, "data-domain": dom, text: inD ? "In domain" : "Outside domain" })),
    el("td", { class: "mono nowrap", text: fixed(p.nearest_similarity) }));
}

export function renderPredictions(preds) {
  say($("predict-msg"), `Predicted ${preds.length}, outside domain ${preds.filter((p) => p.in_domain === false).length}`);
  $("predict-out").replaceChildren(
    el("h3", { id: "predict-res-h", tabindex: "-1", text: "Predictions" }),
    el("div", { class: "tablewrap", role: "region", "aria-label": "Predictions", tabindex: "0" },
      el("table", { id: "pred-table" },
        el("thead", {}, el("tr", {}, ["Compound", "Prediction", "Interval", "Domain", "Similarity"].map((h) => el("th", { scope: "col", text: h })))),
        el("tbody", {}, preds.map(predictionRow)))));
  $("predict-res-h").focus();
}
