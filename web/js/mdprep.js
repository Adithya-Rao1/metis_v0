// MD preparation and analysis: /mdprep. Jobs live on the server (owner-scoped); this page polls them and shows the results.
// Server text is only ever shown through textContent; figures arrive as blobs.
import { confirmDialog, el, getConfig, qs, renderChrome, say } from "./chrome.js";
import { api, authed, bytesToB64, del, describeError, get, post, requireSession, saveBlob } from "./api.js";
import { SharedViewer } from "./viewer.js";
import { initAdvanced } from "./mdadv.js";
import { initAudit } from "./mdaudit.js";
import { initForcefields } from "./mdff.js";
import { wirePdbLookup } from "./pdblookup.js";
import { initTabs, mountWorkbench } from "./workbench.js";

const $ = (id) => document.getElementById(id);
const JOB_RE = /^[0-9a-f]{32}$/;
const user = await requireSession();
renderChrome({ current: "mdprep.html", crumb: "Molecular dynamics", user });
$("md-frame").hidden = false;
$("md-tabs").hidden = false;
initTabs($("md-tabs"), { prep: $("md-frame"), traj: $("traj-panel") }, { traj: (host) => mountWorkbench(host, { frames: true }) });
const viewer = new SharedViewer($("viewer"));
// Advanced mode is shown only when the server says it is on (GET /config md_advanced).
let adv = null;
if ((await getConfig()).md_advanced) {
  adv = initAdvanced($("adv"));
  $("adv-wrap").hidden = false;
  $("adv-wrap").addEventListener("toggle", () => adv.refresh());  // a viewer made inside a closed section has no size
}
// A list of {step, title, items: [[label, value]], level} drawn as boxes (inspection sections and change-log entries).
function boxes(list, id) {
  return el("div", { class: "md-boxes", id }, list.map((e) => el("section", { class: "st", "data-level": e.level || "info" },
    el("header", {}, el("span", { text: (e.step ? `${e.step} | ` : "") + e.title }), e.level === "warning" ? el("b", { text: "WARNING" }) : null),
    el("dl", {}, e.items.flatMap(([k, v]) => [el("dt", { text: String(k) }), el("dd", { text: String(v) })])))));
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const JOB_KEY = "metis.mdprep.job";
const remember = (id) => { try { localStorage.setItem(JOB_KEY, id); } catch { /* storage unavailable */ } };
const forget = () => { try { localStorage.removeItem(JOB_KEY); } catch { /* storage unavailable */ } };
const recall = () => { try { return localStorage.getItem(JOB_KEY); } catch { return null; } };
const audit = initAudit($("audit"), { view: $("audit-view") });
const ff = await initForcefields($("ff"));
const state = { inspected: null, prep: null, timer: null, frames: 0, playing: null };

const src = () => document.querySelector('input[name="src"]:checked').value;
document.querySelectorAll('input[name="src"]').forEach((r) => r.addEventListener("change", () => {
  $("up").disabled = src() !== "upload"; $("pdbid").disabled = src() !== "pdb"; $("pdb-fetch").disabled = src() !== "pdb";
}));
$("pdb-fetch").disabled = true;
wirePdbLookup({ input: $("pdbid"), button: $("pdb-fetch"), status: $("pdb-msg") });

function structureBody() {
  if (src() === "pdb") {
    const id = $("pdbid").value.trim();
    if (!id) throw new Error("Enter a PDB ID.");
    return { pdb_id: id };
  }
  const f = $("up").files[0];
  if (!f) throw new Error("Choose a structure file.");
  return { file: f };
}
async function withStructure(extra) {
  const s = structureBody();
  if (s.pdb_id) return { pdb_id: s.pdb_id, ...extra };
  return { file_b64: bytesToB64(new Uint8Array(await s.file.arrayBuffer())), filename: s.file.name, ...extra };
}

// ---- 1. inspect -------------------------------------------------------------------------------------------------
$("inspect").addEventListener("click", async () => {
  say($("inspect-msg"), "Reading...", "ok");
  try {
    const job = await authed(async () => post("/mdprep/inspect", await withStructure({})));
    if (job.state !== "done") { say($("inspect-msg"), job.error || "The structure could not be read.", "error"); return; }
    const r = job.result;
    state.inspected = job.id;
    audit.reset();
    $("audit-run").disabled = false;
    $("inspection").replaceChildren(el("h2", { text: "Structure" }), boxes(r.sections, "inspection-boxes"));
    $("ligand").replaceChildren(el("option", { value: "", text: "None" }), ...r.ligands.map((l) => el("option", { value: l, text: l })));
    if (r.ligands.length === 1) $("ligand").value = r.ligands[0];
    $("chains").placeholder = r.chains.join(", ") || "A";
    $("options").disabled = !r.ok;
    if (adv && r.ok) { await showStructure(job); loadPka(); }
    say($("inspect-msg"), r.ok ? "" : `Blocked: ${r.blockers.map((b) => b.join(": ")).join("; ")}`, r.ok ? "ok" : "error");
  } catch (e) { say($("inspect-msg"), e.message && !e.status ? e.message : describeError(e).message, "error"); }
});

$("audit-run").addEventListener("click", () => audit.run(state.inspected, Number($("ph").value)));

// The 3D editor draws the structure that was just inspected: a .pdb upload is read locally, anything else comes from the server.
async function showStructure(job) {
  try {
    const f = $("src-up").checked ? $("up").files[0] : null;
    if (f && /\.pdb$/i.test(f.name) && f.size <= 8 * 1024 ** 2) { adv.setStructure(await f.text()); return; }
    const s = await authed(() => get(`/mdprep/jobs/${job.id}/structure`));
    adv.setStructure(s.text);
  } catch { /* the form still works without the picture; residues can be typed */ }
}

// PROPKA values for the editor: a job on the server that finishes after the picture is up; the form works without it.
async function loadPka() {
  try {
    const chains = $("chains").value.split(/[\s,]+/).filter(Boolean);
    const { id } = await authed(async () => post("/mdprep/advinspect", await withStructure({ ph: Number($("ph").value), chains: chains.length ? chains : null })));
    const j = await pollJob(id, () => {});
    if (j.state === "done" && j.result) adv.setPka(j.result);
  } catch { /* no pKa values this time */ }
}

// ---- 2. prepare -------------------------------------------------------------------------------------------------
$("md-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("prep").disabled = true;
  say($("prep-msg"), "Queued...", "ok");
  try {
    const chains = $("chains").value.split(/[\s,]+/).filter(Boolean);
    const body = await withStructure({
      ligand: $("ligand").value || null, ligand_smiles: $("smiles").value.trim() || null, chains: chains.length ? chains : null,
      ph: Number($("ph").value), buffer: Number($("buffer").value), salt: Number($("salt").value),
      temperature: Number($("temp").value), prod_ns: Number($("prodns").value), ...ff.values(),
      ...(audit.jobId() ? { audit_job: audit.jobId() } : {}),
      ...(adv && adv.getSpec() ? { advanced: adv.getSpec() } : {}),
    });
    const { id } = await authed(() => post("/mdprep/jobs", body));
    history.replaceState(null, "", `?job=${id}`);
    remember(id);
    await followPrep(id);
  } catch (e) { say($("prep-msg"), e.message && !e.status ? e.message : describeError(e).message, "error"); }
  $("prep").disabled = false;
});

async function pollJob(id, onTick) {
  for (;;) {
    const j = await authed(() => get(`/mdprep/jobs/${id}`));
    if (j.state === "done" || j.state === "failed") return j;
    onTick(j);
    await sleep(3000);
  }
}

async function followPrep(id) {
  const j = await pollJob(id, (x) => say($("prep-msg"), x.state === "running" ? "Preparing..." : "Queued...", "ok"));
  if (j.state === "failed") {
    const refused = j.result && j.result.refused;
    say($("prep-msg"), refused || j.error || "Preparation failed on this input.", "error");
    return;
  }
  state.prep = id;
  say($("prep-msg"), "", "ok");
  const jobAudit = el("div", { id: "job-audit", class: "au-panel", hidden: true });
  const auditJob = initAudit(jobAudit, { locate: false });
  $("prep-out").replaceChildren(
    el("h2", { text: "Change log" }),
    boxes(j.result.entries, "changelog"),
    el("p", {}, el("select", { id: "dl-format", "aria-label": "Engine" },
      ...ff.formats.map((f) => el("option", { value: f.id, text: f.label }))),
      " ", el("button", { class: "btn primary", type: "button", id: "dl-bundle", text: "Download bundle (zip)",
      onclick: async () => { const r = await authed(() => api("GET", `/mdprep/jobs/${id}/bundle?format=${$("dl-format").value}`, { blob: true })); saveBlob(r.blob, r.filename || "metis_mdprep.zip"); } }),
      " ", el("button", { class: "btn", type: "button", id: "job-audit-run", text: "Audit", onclick: () => auditJob.run(id, Number($("ph").value)) }),
      adv ? el("button", { class: "btn", type: "button", id: "edit-protocol", text: "Edit protocol", onclick: () => editProtocol(id) }) : null,
      " ", el("button", { class: "btn", type: "button", id: "delete-prep", text: "Delete this job", onclick: deletePrep })),
    jobAudit);
  $("run-panel").hidden = false; $("results-panel").hidden = false;
  await refreshRun();
  await refreshFiles();
}

// Replace the protocol of the prepared system (before it is run): the standard stages or a customised set.
async function editProtocol(id) {
  const host = el("div", { id: "protocol-edit" });
  const form = initAdvanced(host, { protocolOnly: true });
  let rec = {};
  try { rec = await authed(() => get(`/mdprep/jobs/${id}/recipe`)); } catch { /* start from the standard protocol */ }
  if (rec.advanced && rec.advanced.protocol) form.setSpec({ protocol: rec.advanced.protocol });
  const msg = el("p", { class: "legend", role: "status", "aria-live": "polite" });
  const apply = el("button", { class: "btn primary", type: "button", id: "apply-protocol", text: "Apply protocol", onclick: async () => {
    apply.disabled = true;
    try {
      const s = form.getSpec();
      const r = await authed(() => post(`/mdprep/jobs/${id}/protocol`, { protocol: s && s.protocol ? s.protocol : {} }));
      say(msg, `Protocol updated: ${r.stages.join(", ")}`, "ok");
    } catch (e) { say(msg, describeError(e).message, "error"); }
    apply.disabled = false;
  } });
  $("prep-out").append(el("h2", { text: "Edit protocol" }), host, el("p", {}, apply), msg);
  $("protocol-edit").scrollIntoView({ block: "nearest" });
}

// ---- 3. simulation ----------------------------------------------------------------------------------------------
async function refreshRun() {
  if (!state.prep) return;
  const s = await authed(() => get(`/mdprep/jobs/${state.prep}/simulation`));
  const running = s.status === "running";
  $("run-start").disabled = !s.enabled || running;
  $("run-stop").disabled = !running;
  const pct = s.total_ns ? Math.min(100, (100 * s.done_ns) / s.total_ns) : 0;
  $("run-bar").value = s.status === "finished" ? 100 : pct;
  const bits = [s.status];
  if (s.stage) bits.push(`stage ${s.stage}`);
  if (s.total_ns) bits.push(`${s.done_ns} of ${s.total_ns} ns`);
  if (s.ns_per_day) bits.push(`${s.ns_per_day} ns/day`);
  if (s.eta_h != null) bits.push(`ETA ${s.eta_h} h`);
  $("run-text").textContent = bits.join(" | ");
  $("run-log").hidden = !s.log_tail;
  $("run-log").textContent = s.log_tail || "";
  clearTimeout(state.timer);
  if (running) state.timer = setTimeout(() => { refreshRun().catch(() => {}); refreshFiles().catch(() => {}); }, 5000);
  else await refreshFiles();
}
$("run-start").addEventListener("click", async () => {
  try { await authed(() => post(`/mdprep/jobs/${state.prep}/simulation`, {})); await refreshRun(); } catch (e) { $("run-text").textContent = describeError(e).message; }
});
$("run-stop").addEventListener("click", async () => {
  try { await authed(() => post(`/mdprep/jobs/${state.prep}/simulation/stop`, {})); await sleep(1500); await refreshRun(); } catch (e) { $("run-text").textContent = describeError(e).message; }
});

// ---- uploads of the three result files ---------------------------------------------------------------------------
$("upload").addEventListener("click", async () => {
  const chosen = [...document.querySelectorAll("[data-name]")].filter((i) => i.files[0]);
  if (!chosen.length) { say($("upload-msg"), "Choose at least one file.", "error"); return; }
  try {
    for (const i of chosen) {
      say($("upload-msg"), `Uploading ${i.dataset.name}...`, "ok");
      await authed(() => api("PUT", `/mdprep/jobs/${state.prep}/results/${i.dataset.name}`, { body: i.files[0] }));
    }
    say($("upload-msg"), "Uploaded", "ok");
    await refreshFiles();
  } catch (e) { say($("upload-msg"), describeError(e).message, "error"); }
});
async function refreshFiles() {
  const f = await authed(() => get(`/mdprep/jobs/${state.prep}/files`));
  const missing = f.needed.filter((n) => !f.present.includes(n));
  document.querySelectorAll("[data-have]").forEach((s) => { s.textContent = f.present.includes(s.dataset.have) ? "uploaded" : ""; });
  $("make-report").disabled = missing.length > 0;
  $("make-viewer").disabled = missing.length > 0;
}

// ---- 4. report --------------------------------------------------------------------------------------------------
$("make-report").addEventListener("click", async () => {
  $("make-report").disabled = true;
  try {
    const { id } = await authed(() => post(`/mdprep/jobs/${state.prep}/analysis`, { max_frames: 600 }));
    await watchReport(id);
  } catch (e) { say($("report-msg"), describeError(e).message, "error"); }
  $("make-report").disabled = false;
});
async function watchReport(id) {
  try {
    const j = await pollJob(id, () => say($("report-msg"), "Analysing the trajectory...", "ok"));
    if (j.state === "failed") { say($("report-msg"), j.error || "The analysis failed.", "error"); return; }
    say($("report-msg"), "", "ok");
    const [md, data] = await Promise.all([authed(() => api("GET", `/mdprep/jobs/${id}/report`, { text: true })), authed(() => get(`/mdprep/jobs/${id}/report.json`))]);
    const figs = await Promise.all(data.figures.map(async (n) => {
      const r = await authed(() => api("GET", `/mdprep/jobs/${id}/figures/${n}`, { blob: true }));
      return el("img", { class: "mol", src: URL.createObjectURL(r.blob), alt: n.replace(/^\d+_/, "").replace(/\.png$/, "").replace(/_/g, " ") });
    }));
    $("report-out").replaceChildren(el("pre", { class: "mono", id: "report-text", text: md }), ...figs);
    $("dl-report").hidden = false;
    $("dl-report").onclick = async () => { const r = await authed(() => api("GET", `/mdprep/jobs/${id}/report.zip`, { blob: true })); saveBlob(r.blob, r.filename || "metis_md_report.zip"); };
  } catch (e) { say($("report-msg"), describeError(e).message, "error"); }
}

// ---- 5. 3D trajectory -------------------------------------------------------------------------------------------
$("make-viewer").addEventListener("click", async () => {
  $("make-viewer").disabled = true;
  try {
    const { id } = await authed(() => post(`/mdprep/jobs/${state.prep}/viewer`, {}));
    const j = await pollJob(id, () => say($("viewer-msg"), "Preparing frames...", "ok"));
    if (j.state === "failed") { say($("viewer-msg"), j.error || "The 3D view could not be prepared.", "error"); return; }
    say($("viewer-msg"), "", "ok");
    const [info, pdb] = await Promise.all([authed(() => get(`/mdprep/jobs/${id}/viewer/info`)), authed(() => api("GET", `/mdprep/jobs/${id}/viewer/traj.pdb`, { text: true }))]);
    showTrajectory(info, pdb);
  } catch (e) { say($("viewer-msg"), describeError(e).message, "error"); }
  $("make-viewer").disabled = false;
});

function showTrajectory(info, pdb) {
  if (!viewer.ok) { say($("viewer-msg"), "3D unavailable", "error"); return; }
  const v = viewer.v;
  v.removeAllModels();
  v.addModelsAsFrames(pdb, "pdb");
  v.setStyle({}, { cartoon: { color: "#98a3ae", opacity: 0.85 } });
  v.setStyle({ resn: "LIG" }, { stick: { radius: 0.2, colorscheme: "greenCarbon" } });
  v.zoomTo(); v.render();
  state.frames = info.frames;
  const slider = $("frame");
  slider.max = String(info.frames - 1); slider.value = "0"; slider.disabled = false; $("play").disabled = false;
  const go = (i) => { v.setFrame(i); v.render(); $("frame-t").textContent = `frame ${i} | ${info.times_ns[i]} ns`; };
  slider.oninput = () => go(Number(slider.value));
  $("play").onclick = () => {
    if (state.playing) { clearInterval(state.playing); state.playing = null; $("play").textContent = "Play"; return; }
    $("play").textContent = "Pause";
    state.playing = setInterval(() => { const n = (Number(slider.value) + 1) % info.frames; slider.value = String(n); go(n); }, 250);
  };
  go(0);
}

// ---- delete the job (files, results and the analyses made from it) ---------------------------------------------
async function deletePrep() {
  const id = state.prep;
  if (!id) return;
  const ok = await confirmDialog({ title: "Delete this job?", body: "The prepared system, the files you uploaded, and the analyses and 3D views made from it are removed from the server. This cannot be undone.", okLabel: "Delete job" });
  if (!ok) { $("delete-prep").focus(); return; }
  try {
    await authed(() => del(`/mdprep/jobs/${id}`));
  } catch (e) {
    // 409 while something is running: the server says what to do (wait, or stop the simulation first)
    say($("prep-msg"), describeError(e).message, "error");
    $("delete-prep").focus();
    return;
  }
  clearTimeout(state.timer); clearInterval(state.playing);
  state.prep = null; forget();
  history.replaceState(null, "", location.pathname);
  $("prep-out").replaceChildren();
  $("run-panel").hidden = true; $("results-panel").hidden = true;
  say($("prep-msg"), "Job deleted.", "ok");
}

// ---- reopen a job from the address bar -------------------------------------------------------------------------
// The job runs on the server, so leaving the page does not stop it; the id is kept so coming back picks it up again.
const follow = (id) => {
  history.replaceState(null, "", `?job=${id}`);
  followPrep(id).catch((e) => {
    if (e && e.status === 404) { forget(); history.replaceState(null, "", location.pathname); $("prep-msg").replaceChildren(); return; }
    say($("prep-msg"), describeError(e).message, "error");
  });
};
const linked = qs("job"), last = recall();
if (linked && JOB_RE.test(linked)) follow(linked);
else if (last && JOB_RE.test(last)) {
  // A fresh visit starts empty; the last job is offered, not opened.
  $("prep-msg").replaceChildren(el("button", { class: "btn small", type: "button", id: "resume-job", text: "Resume your last job", onclick: () => follow(last) }));
}
