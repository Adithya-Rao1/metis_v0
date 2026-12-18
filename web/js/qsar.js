// QSAR: /qsar. Jobs live on the server (owner-scoped). The CSV is read in this browser only to fill the column lists; it is sent
// once, on submit. Server text is only ever shown through textContent. No alert/confirm dialogs.
import { el, fmtDate, getConfig, qs, renderChrome, say, showFieldErrors, confirmDialog, stateBox } from "./chrome.js";
import { API_BASE, ApiError, authed, bytesToB64, del, describeError, get, post, requireSession } from "./api.js";

const $ = (id) => document.getElementById(id);
// Client-side limits. They mirror the API's (backend QSAR limits); the server enforces its own and answers too_large / bad_csv.
export const LIMITS = { csvBytes: 1_200_000, csvRows: 10000, minRows: 50, smiles: 50, smilesChars: 400 }; // the server's own limits (backend/qsar/limits.py)
const JOB_RE = /^[0-9A-Za-z_-]{6,64}$/;
// Figure names served by GET /qsar/jobs/{id}/figure/{name}.png. A figure the server does not have is left out.
const FIGURES = [["fig_parity", "Predicted against measured values on the test set"], ["fig_models", "Error of each candidate model: grouped cross-validation on the training part (bars) and on the test set (dots)"]];
const POLL = { start: 1000, factor: 1.5, max: 15000, maxErrors: 5 };

const user = await requireSession();
renderChrome({ current: "qsar.html", crumb: "QSAR", user });

const unavailable = (msg = "QSAR modelling is not available in this preview.") => {
  $("page-state").replaceChildren(stateBox("empty", msg, { id: "qsar-unavailable" }));
  $("qsar-frame").hidden = true;
};
const cfg = await getConfig();
const enabled = cfg.qsar === true;
if (!enabled) unavailable();

const state = { job: null, timer: null, token: 0, fetchOk: cfg.qsar_fetch === true, headers: null, file: null };
$("lim-mb").textContent = String(LIMITS.csvBytes / 1e6);
$("lim-rows").textContent = LIMITS.csvRows.toLocaleString("en-US");
$("lim-smiles").textContent = String(LIMITS.smiles);
$("chembl-opt").hidden = !state.fetchOk;

const source = () => document.querySelector('input[name="source"]:checked').value;
function syncSource() {
  const csv = source() === "csv";
  $("csv-fields").hidden = !csv;
  $("chembl-fields").hidden = csv;
}
document.querySelectorAll('input[name="source"]').forEach((r) => r.addEventListener("change", syncSource));
function disableFetch() {
  state.fetchOk = false; $("chembl-opt").hidden = true; $("src-csv").checked = true; syncSource();
}

// ---- CSV header, read here ----
// Splits one CSV line on commas, honouring double quotes.
export function splitLine(line) {
  const out = []; let cur = "", q = false;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (q) { if (c === '"') { if (line[i + 1] === '"') { cur += '"'; i++; } else q = false; } else cur += c; }
    else if (c === '"') q = true;
    else if (c === ",") { out.push(cur); cur = ""; }
    else cur += c;
  }
  out.push(cur);
  return out.map((s) => s.trim());
}
const SMILES_GUESS = /smiles/i, VALUE_GUESS = /standard_value|ic50|ki$|kd|ec50|activity|value|pic50|label/i;
function fillColumns(headers) {
  for (const [id, guess] of [["smiles-col", SMILES_GUESS], ["value-col", VALUE_GUESS]]) {
    const sel = $(id);
    sel.replaceChildren(el("option", { value: "", text: "Choose a column" }), ...headers.map((h) => el("option", { value: h, text: h })));
    sel.disabled = false;
    const g = headers.find((h) => guess.test(h) && !(id === "value-col" && SMILES_GUESS.test(h)));
    if (g) sel.value = g;
  }
}
function resetColumns() {
  for (const id of ["smiles-col", "value-col"]) { $(id).replaceChildren(el("option", { value: "", text: "Choose a file first" })); $(id).disabled = true; }
}
$("csv-file").addEventListener("change", async () => {
  const f = $("csv-file").files[0];
  state.file = f || null; state.headers = null; resetColumns(); say($("csv-info"), "");
  if (!f) return;
  if (f.size > LIMITS.csvBytes) { say($("csv-info"), `This file is ${(f.size / 1e6).toFixed(1)} MB; the limit is ${LIMITS.csvBytes / 1e6} MB.`, "error"); return; }
  const text = await f.text();
  const lines = text.split(/\r?\n/).filter((l) => l.trim());
  const headers = lines.length ? splitLine(lines[0].replace(/^﻿/, "")).filter(Boolean) : [];
  if (headers.length < 2) { say($("csv-info"), "No header with at least two comma-separated columns was found in this file.", "error"); return; }
  state.headers = headers; state.rows = lines.length - 1;
  fillColumns(headers);
  say($("csv-info"), `${f.name}: ${headers.length} columns, ${state.rows.toLocaleString("en-US")} data rows.`);
});

// ---- create ----
function validateForm() {
  const errs = {};
  if (source() === "csv") {
    if (!state.file) errs.csv_file = "Choose a CSV file.";
    else if (state.file.size > LIMITS.csvBytes) errs.csv_file = `The file is over the ${LIMITS.csvBytes / 1e6} MB limit.`;
    else if (!state.headers) errs.csv_file = "The file has no usable header row.";
    else if (state.rows > LIMITS.csvRows) errs.csv_file = `The file has ${state.rows.toLocaleString("en-US")} rows; the limit is ${LIMITS.csvRows.toLocaleString("en-US")}.`;
    else if (state.rows < LIMITS.minRows) errs.csv_file = `The file has ${state.rows} data rows; at least ${LIMITS.minRows} are needed.`;
    if (state.headers) {
      if (!$("smiles-col").value) errs.smiles_col = "Choose the SMILES column.";
      if (!$("value-col").value) errs.value_col = "Choose the activity value column.";
      else if ($("value-col").value === $("smiles-col").value) errs.value_col = "The value column must differ from the SMILES column.";
    }
  } else if (!/^CHEMBL\d{1,9}$/i.test($("chembl-target").value.trim())) errs.chembl_target = "Enter a ChEMBL target ID such as CHEMBL203.";
  return errs;
}
async function buildBody() {
  const common = { value_unit: $("unit").value, log_transform: $("logt").checked, preset: $("preset").value, split: $("split").value };
  if (source() === "chembl") return { source: "chembl", chembl_target: $("chembl-target").value.trim().toUpperCase(), activity_type: $("activity-type").value, ...common };
  return { source: "csv", csv_b64: bytesToB64(await state.file.arrayBuffer()), smiles_col: $("smiles-col").value, value_col: $("value-col").value, ...common };
}
$("qsar-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = $("qsar-form");
  say($("form-error"), "");
  const errs = validateForm();
  showFieldErrors(form, errs, { alert: false });
  const first = Object.keys(errs)[0];
  if (first) { form.querySelector(`[name="${first}"]`).focus(); return; }
  $("create").disabled = true;
  say($("form-msg"), "Sending...", "ok");
  try {
    const { id } = await authed(async () => post("/qsar/jobs", await buildBody()));
    say($("form-msg"), "Job created.", "ok");
    await refreshJobs();
    await openJob(id, { focus: true });
  } catch (e) {
    say($("form-msg"), "");
    showCreateError(e, form);
  }
  $("create").disabled = false;
});
function showCreateError(e, form) {
  const code = e instanceof ApiError ? e.code : null;
  const msgOf = () => (e.detail && typeof e.detail === "object" && e.detail.message ? String(e.detail.message) : describeError(e).message);
  if (code === "fetch_disabled") {
    disableFetch();
    say($("form-error"), "Fetching from ChEMBL is not enabled on this server. Upload a CSV instead.", "error");
  } else if (code === "bad_target") {
    showFieldErrors(form, { chembl_target: msgOf() }, { alert: false });
    $("chembl-target").focus();
  } else if (code === "bad_csv" || code === "too_large") {
    showFieldErrors(form, { csv_file: msgOf() }, { alert: false });
    $("csv-file").focus();
  } else if (e instanceof ApiError && e.status === 404) {
    unavailable();
  } else say($("form-error"), msgOf(), "error"); // quota, busy, anything else
}

// ---- job list ----
async function refreshJobs() {
  const host = $("jobs");
  try {
    const { jobs } = await authed(() => get("/qsar/jobs"));
    if (!jobs.length) { host.replaceChildren(stateBox("empty", "No jobs yet.")); return; }
    host.replaceChildren(el("div", { class: "tablewrap", role: "region", "aria-label": "Your QSAR jobs", tabindex: "0" },
      el("table", { id: "jobs-table" }, el("thead", {}, el("tr", {}, ["Created", "Source", "Preset", "Rows", "State", "Action"].map((h) => el("th", { scope: "col", text: h })))),
        el("tbody", {}, jobs.map((j) => el("tr", { "data-job": j.id },
          el("td", { class: "nowrap", text: fmtDate(j.created * 1000) }), el("td", { text: j.source === "chembl" ? "ChEMBL" : "CSV" }), el("td", { text: j.preset || "" }),
          el("td", { text: j.n_rows != null ? String(j.n_rows) : "" }), el("td", {}, el("span", { class: "chip", text: j.state })),
          el("td", {}, el("a", { href: `?job=${encodeURIComponent(j.id)}`, "aria-label": `Open job from ${fmtDate(j.created * 1000)},${j.state}`, text: "Open", onclick: (ev) => { ev.preventDefault(); openJob(j.id, { focus: true }); } }))))))));
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) { unavailable(); return; }
    host.replaceChildren(stateBox("error", describeError(e).message, { retry: refreshJobs }));
  }
}

// ---- one job: polling ----
function stopPolling() { clearTimeout(state.timer); state.timer = null; state.token++; }
const jobLine = (j) => `State: ${j.state}${j.stage ? `, ${j.stage}` : ""}.`;

async function openJob(id, { focus = false } = {}) {
  if (!JOB_RE.test(id)) return;
  stopPolling();
  const token = state.token;
  state.job = { id, state: null };
  history.replaceState(null, "", `?job=${encodeURIComponent(id)}`);
  $("detail-panel").hidden = false; $("predict-panel").hidden = true;
  $("job-result").replaceChildren(); $("predict-out").replaceChildren(); say($("predict-msg"), "");
  say($("job-status"), "Loading...");
  if (focus) $("detail-h").focus();
  let delay = POLL.start, errors = 0, last = "";
  const tick = async () => {
    if (token !== state.token) return;
    try {
      const j = await authed(() => get(`/qsar/jobs/${encodeURIComponent(id)}`));
      if (token !== state.token) return;
      errors = 0;
      const line = jobLine(j);
      if (line !== last) { say($("job-status"), line); last = line; } // announced politely, only when it changes
      state.job = { id, state: j.state };
      if (j.state === "done" || j.state === "failed") { renderJob(j); refreshJobs(); return; }
    } catch (e) {
      if (token !== state.token) return;
      if (e instanceof ApiError && e.status === 404) { say($("job-status"), "This job was not found. It may have been deleted."); $("detail-panel").hidden = true; return; }
      if (++errors >= POLL.maxErrors) {
        $("job-result").replaceChildren(stateBox("error", describeError(e).message, { retry: () => openJob(id) }));
        say($("job-status"), "Could not reach the server; stopped checking."); return;
      }
    }
    delay = Math.min(POLL.max, delay * POLL.factor);
    state.timer = setTimeout(tick, delay);
  };
  state.timer = setTimeout(tick, 0);
}

const pct = (v) => `${Math.round(Number(v) * (Number(v) <= 1 ? 100 : 1))}%`;
const f3 = (v) => (v == null || !Number.isFinite(Number(v)) ? "n/a" : Number(v).toFixed(3));
const f2 = (v) => (v == null || !Number.isFinite(Number(v)) ? "n/a" : Number(v).toFixed(2));
const table = (label, head, rows, id) => el("div", { class: "tablewrap", role: "region", "aria-label": label, tabindex: "0" },
  el("table", { id }, el("caption", { text: label }), el("thead", {}, el("tr", {}, head.map((h) => el("th", { scope: "col", text: h })))),
    el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { class: i ? "mono" : "", text: String(c) })))))));

function renderJob(j) {
  const host = $("job-result");
  if (j.state === "failed") {
    say($("job-status"), "State: failed.");
    host.replaceChildren(el("div", { class: "state state-error", id: "job-failed", "data-state": "error", role: "alert" },
      el("b", { text: "This job failed." }), " ", el("span", { text: j.error || "No further detail was given." }),
      j.error_code ? el("span", { class: "mono", text: ` (${j.error_code})` }) : null));
    $("predict-panel").hidden = true;
    return;
  }
  const r = j.result || {}, m = r.metrics || {};
  const beats = r.beats_baseline === true;
  const kids = [];
  if (r.attribution) kids.push(el("p", { class: "attribution note-box", "data-testid": "attribution", text: r.attribution }));
  kids.push(el("div", { class: "verdict note-box", "data-testid": "verdict", "data-beats": String(beats), role: "note" },
    el("h3", { text: beats ? "Compared with the baseline" : "This model does NOT beat the baseline" }),
    el("p", { text: beats
      ? `On the held-out test set the model's RMSE (${f3(m.rmse)}) is lower than the baseline's (${f3(m.baseline_rmse)}). This is one split of your data. It says nothing about compounds unlike the training set, and a lower RMSE than a baseline is not a measure of how well it predicts new work.`
      : `On the held-out test set the model's RMSE (${f3(m.rmse)}) is not lower than the baseline's (${f3(m.baseline_rmse)}). It does not predict better than the baseline, so it should not be used. Predictions are switched off for this job.` })));
  const rows = [["Test RMSE", f3(m.rmse)], ["Baseline RMSE", f3(m.baseline_rmse)], ["Test R2", f3(m.r2)]];
  if (m.y_random_r2 != null) rows.push(["Y-randomised R2 (labels shuffled)", f3(m.y_random_r2)]);
  rows.push(["Training compounds", String(r.n_train)], ["Test compounds", String(r.n_test)]);
  kids.push(el("h3", { text: "Test-set results" }), table("Metrics on the held-out test set", ["Measure", "Value"], rows, "metrics-table"));
  kids.push(el("p", { class: "mt8", id: "coverage", text: `Coverage: ${pct(r.coverage)} of test compounds are inside the model's applicability domain (similarity to the training set of at least ${f2(r.domain_threshold)}). Predictions outside it are marked unreliable.` }));
  kids.push(el("h3", { text: "Curation" }), r.curation && r.curation.length
    ? table("Rows removed at each curation step", ["Step", "Rows removed"], r.curation.map((c) => [c.step, c.removed]), "curation-table")
    : el("p", { class: "legend", text: "No curation steps were reported." }));
  if (r.warnings && r.warnings.length) kids.push(el("h3", { text: "Warnings" }), el("ul", { id: "warnings", class: "loglist" }, r.warnings.map((w) => el("li", { text: w }))));
  const base = `${API_BASE}/qsar/jobs/${encodeURIComponent(j.id)}`;
  const figs = el("div", { class: "figs", id: "figures" });
  for (const [name, alt] of FIGURES) {
    const img = el("img", { src: `${base}/figure/${name}.png`, alt, loading: "lazy" });
    const fig = el("figure", { class: "fig" }, img, el("figcaption", { class: "legend", text: alt }));
    img.addEventListener("error", () => fig.remove());
    figs.append(fig);
  }
  kids.push(el("h3", { text: "Figures" }), figs);
  kids.push(el("p", { class: "mt8" }, el("a", { id: "report-link", href: `${base}/report.md`, text: "Download report.md", download: "report.md" })));
  host.replaceChildren(...kids);
  const panel = $("predict-panel");
  panel.hidden = false;
  $("smiles-in").disabled = !beats; $("predict-btn").disabled = !beats;
  say($("predict-msg"), beats ? "" : "Predictions are off: this model does not beat the baseline.");
}

// ---- predict ----
$("predict-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.currentTarget;
  const list = $("smiles-in").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  let err = null;
  if (!list.length) err = "Enter at least one SMILES.";
  else if (list.length > LIMITS.smiles) err = `Enter at most ${LIMITS.smiles} SMILES; you entered ${list.length}.`;
  else if (list.some((s) => s.length > LIMITS.smilesChars)) err = `Each SMILES must be at most ${LIMITS.smilesChars} characters.`;
  showFieldErrors(form, err ? { smiles: err } : {}, { alert: false });
  if (err) { $("smiles-in").focus(); return; }
  $("predict-btn").disabled = true;
  say($("predict-msg"), "Predicting...");
  try {
    const { predictions } = await authed(() => post(`/qsar/jobs/${encodeURIComponent(state.job.id)}/predict`, { smiles: list }));
    renderPredictions(predictions);
  } catch (e) {
    say($("predict-msg"), "");
    const msg = e instanceof ApiError && e.detail && typeof e.detail === "object" && e.detail.message ? String(e.detail.message) : describeError(e).message;
    showFieldErrors(form, { smiles: msg }, { alert: false }); $("smiles-in").focus();
  }
  $("predict-btn").disabled = false;
});

function renderPredictions(preds) {
  const out = preds.filter((p) => p.in_domain === false).length;
  say($("predict-msg"), `${preds.length} predicted, ${out} outside the model's domain.`);
  const rows = preds.map((p) => {
    const inD = p.in_domain === true;
    const badge = el("span", { class: `dom ${inD ? "dom-in" : "dom-out"}`, "data-domain": inD ? "in" : "out", text: inD ? "In domain" : "Outside domain: unreliable" });
    const note = [`Nearest training similarity ${f2(p.nearest_similarity)}`, p.note].filter(Boolean).join(". ");
    return el("tr", { class: inD ? "" : "ood", "data-domain": inD ? "in" : "out" },
      el("td", { class: "mono smi", text: p.canonical || p.smiles }),
      el("td", { class: "mono nowrap", text: p.prediction == null ? "n/a" : f2(p.prediction) }),
      el("td", { class: "mono nowrap", text: p.lower == null ? "n/a" : `${f2(p.lower)} to ${f2(p.upper)}` }),
      el("td", {}, badge), el("td", { class: "mono nowrap", text: f2(p.nearest_similarity) }), el("td", { text: p.note || (inD ? "" : "Not similar enough to the training set; treat this value as unreliable.") }));
  });
  $("predict-out").replaceChildren(
    el("h3", { id: "predict-res-h", tabindex: "-1", text: "Predictions" }),
    out ? el("p", { class: "note-box", id: "ood-summary", text: `${out} of ${preds.length} compounds are outside the model's domain. Their values are shown but are unreliable.` }) : null,
    el("div", { class: "tablewrap", role: "region", "aria-label": "Predictions", tabindex: "0" },
      el("table", { id: "pred-table" }, el("caption", { text: "Predictions with interval and domain check" }),
        el("thead", {}, el("tr", {}, ["Compound", "Prediction", "Interval", "Domain", "Similarity", "Note"].map((h) => el("th", { scope: "col", text: h })))),
        el("tbody", {}, rows))));
  $("predict-res-h").focus();
}

// ---- delete ----
$("delete-job").addEventListener("click", async () => {
  const id = state.job && state.job.id;
  if (!id) return;
  const ok = await confirmDialog({ title: "Delete this job?", body: "The job, its model and its results are removed from the server. This cannot be undone.", okLabel: "Delete job" });
  if (!ok) { $("delete-job").focus(); return; }
  try {
    await authed(() => del(`/qsar/jobs/${encodeURIComponent(id)}`));
    stopPolling(); state.job = null;
    history.replaceState(null, "", location.pathname);
    $("detail-panel").hidden = true; $("predict-panel").hidden = true;
    await refreshJobs();
    say($("form-msg"), "Job deleted.");
    $("jobs-h").focus();
  } catch (e) {
    say($("job-status"), describeError(e).message, "error");
    $("delete-job").focus();
  }
});

// ---- start ----
if (enabled) {
  $("qsar-frame").hidden = false;
  syncSource();
  await refreshJobs();
  const want = qs("job");
  if (want && JOB_RE.test(want) && !$("qsar-frame").hidden) openJob(want);
}
