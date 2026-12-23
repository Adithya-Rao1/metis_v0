// In-browser structure and trajectory workbench on 3Dmol: open local files, restyle, measure, edit, export. Files never leave the browser.
import { el, svg } from "./chrome.js";
import { saveBlob } from "./api.js";
import { webglAvailable } from "./viewer.js";

const STRUCTURE_FORMATS = { pdb: "pdb", ent: "pdb", pdbqt: "pdbqt", cif: "cif", mmcif: "cif", sdf: "sdf", mol: "sdf", mol2: "mol2", xyz: "xyz", gro: "gro" };
const FRAME_FORMATS = { pdb: "pdb", ent: "pdb", xyz: "xyz" };
const WATER = ["HOH", "WAT", "TIP3", "SOL"];
const SCOPES = { protein: { hetflag: false }, ligands: { hetflag: true, not: { resn: WATER } }, waters: { resn: WATER }, all: {} };
const SCHEMES = { chain: { colorscheme: "chain" }, spectrum: { color: "spectrum" }, element: { colorscheme: "Jmol" }, gray: { color: "#98a3ae" } };
const MAX_BYTES = 200e6;

export const extOf = (name) => (name.toLowerCase().match(/\.([a-z0-9]+)$/) || [])[1] || "";

// "A:790-800, B:12, LIG, C" -> 3Dmol selection specs; null when a token is not understood.
export function parseSelection(text) {
  const out = [];
  for (const t of text.split(/[\s,;]+/).filter(Boolean)) {
    let m = t.match(/^(?:([A-Za-z0-9]):)?(\d+(?:-\d+)?)$/);
    if (m) { out.push({ ...(m[1] ? { chain: m[1] } : {}), resi: m[2] }); continue; }
    m = t.match(/^([A-Za-z0-9]):([A-Za-z0-9]{2,4})$/);
    if (m) { out.push({ chain: m[1], resn: m[2].toUpperCase() }); continue; }
    if (/^[A-Za-z]$/.test(t)) { out.push({ chain: t }); continue; }
    if (/^[A-Za-z][A-Za-z0-9]{1,3}$/.test(t)) { out.push({ resn: t.toUpperCase() }); continue; }
    return null;
  }
  return out.length ? out : null;
}

// Per-frame C-alpha coordinates of a multi-model PDB (or null for other formats).
export function pdbFrames(text) {
  const frames = []; let cur = null, sawModel = false;
  for (const line of text.split("\n")) {
    if (line.startsWith("MODEL")) { sawModel = true; cur = []; }
    else if (line.startsWith("ENDMDL")) { if (cur) frames.push(cur); cur = null; }
    else if (sawModel && cur && line.startsWith("ATOM") && line.slice(12, 16).trim() === "CA") cur.push([+line.slice(30, 38), +line.slice(38, 46), +line.slice(46, 54)]);
  }
  return frames;
}

const centroid = (p) => p.reduce((a, q) => [a[0] + q[0], a[1] + q[1], a[2] + q[2]], [0, 0, 0]).map((x) => x / p.length);
export function radiusOfGyration(p) {
  const c = centroid(p);
  return Math.sqrt(p.reduce((s, q) => s + (q[0] - c[0]) ** 2 + (q[1] - c[1]) ** 2 + (q[2] - c[2]) ** 2, 0) / p.length);
}

function jacobiLargest(a) {
  const n = 4, v = Array.from({ length: n }, (_, i) => Array.from({ length: n }, (_, j) => (i === j ? 1 : 0)));
  for (let sweep = 0; sweep < 50; sweep++) {
    let off = 0;
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) off += a[i][j] ** 2;
    if (off < 1e-18) break;
    for (let p = 0; p < n; p++) for (let q = p + 1; q < n; q++) {
      if (Math.abs(a[p][q]) < 1e-30) continue;
      const th = (a[q][q] - a[p][p]) / (2 * a[p][q]), t = Math.sign(th || 1) / (Math.abs(th) + Math.sqrt(th * th + 1)), c = 1 / Math.sqrt(t * t + 1), s = t * c;
      for (let k = 0; k < n; k++) { const x = a[k][p], y = a[k][q]; a[k][p] = c * x - s * y; a[k][q] = s * x + c * y; }
      for (let k = 0; k < n; k++) { const x = a[p][k], y = a[q][k]; a[p][k] = c * x - s * y; a[q][k] = s * x + c * y; }
    }
  }
  return Math.max(a[0][0], a[1][1], a[2][2], a[3][3]);
}

// RMSD after the optimal superposition (Horn's quaternion method).
export function fittedRmsd(ref, cur) {
  const n = ref.length, a = centroid(ref), b = centroid(cur);
  const S = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]; let ga = 0, gb = 0;
  for (let i = 0; i < n; i++) {
    const p = [0, 1, 2].map((k) => ref[i][k] - a[k]), q = [0, 1, 2].map((k) => cur[i][k] - b[k]);
    for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) S[r][c] += p[r] * q[c];
    ga += p[0] ** 2 + p[1] ** 2 + p[2] ** 2; gb += q[0] ** 2 + q[1] ** 2 + q[2] ** 2;
  }
  const [[xx, xy, xz], [yx, yy, yz], [zx, zy, zz]] = S;
  const N = [[xx + yy + zz, yz - zy, zx - xz, xy - yx], [yz - zy, xx - yy - zz, xy + yx, zx + xz], [zx - xz, xy + yx, -xx + yy - zz, yz + zy], [xy - yx, zx + xz, yz + zy, -xx - yy + zz]];
  return Math.sqrt(Math.max(0, (ga + gb - 2 * jacobiLargest(N)) / n));
}

const readText = (file) => new Promise((resolve, reject) => {
  const r = new FileReader();
  r.onload = () => resolve(String(r.result)); r.onerror = () => reject(r.error);
  r.readAsText(file);
});

export function initTabs(tabsHost, panels, mounts = {}) {
  const tabs = [...tabsHost.querySelectorAll('[role="tab"]')], mounted = new Set();
  const select = (id) => {
    for (const t of tabs) { const on = t.dataset.tab === id; t.setAttribute("aria-selected", String(on)); t.tabIndex = on ? 0 : -1; }
    for (const [k, node] of Object.entries(panels)) node.hidden = k !== id;
    if (mounts[id] && !mounted.has(id)) { mounted.add(id); mounts[id](panels[id]); }
    history.replaceState(null, "", id === tabs[0].dataset.tab ? location.pathname + location.search : `#${id}`);
  };
  for (const t of tabs) t.addEventListener("click", () => select(t.dataset.tab));
  tabsHost.addEventListener("keydown", (e) => {
    const i = tabs.indexOf(document.activeElement);
    if (i < 0 || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    const n = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length]; n.focus(); select(n.dataset.tab);
  });
  const hash = location.hash.slice(1);
  select(tabs.some((t) => t.dataset.tab === hash) ? hash : tabs[0].dataset.tab);
  return select;
}

function option(value, text) { return el("option", { value, text }); }
function labeled(text, control) { return el("label", { class: "wb-field" }, el("span", { text }), control); }

export function mountWorkbench(host, { frames = false } = {}) {
  const formats = frames ? FRAME_FORMATS : STRUCTURE_FORMATS;
  const ok = webglAvailable() && typeof window.$3Dmol !== "undefined";
  const view = el("div", { class: "viewer wb-view", role: "img", "aria-label": frames ? "Trajectory viewer" : "Structure viewer", "data-testid": "wb-view" });
  const msg = el("p", { class: "legend", role: "status", "aria-live": "polite", "data-testid": "wb-msg" });
  const list = el("ul", { class: "wb-list", "data-testid": "wb-models" });
  const picks = el("ul", { class: "wb-list", "data-testid": "wb-measures" });
  const charts = el("div", { class: "wb-charts", "data-testid": "wb-charts" });
  const input = el("input", { type: "file", id: `${frames ? "tr" : "st"}-files`, "data-testid": "wb-file", multiple: !frames, accept: Object.keys(formats).map((x) => "." + x).join(",") });
  const say = (t) => { msg.textContent = t; };
  let v = null;
  if (ok) {
    v = window.$3Dmol.createViewer(view, { backgroundColor: "#1b2026", antialias: true });
    for (const c of view.querySelectorAll("canvas[id]")) c.removeAttribute("id");
    view.dataset.webgl = "on";
  } else {
    view.append(el("div", { class: "gl-notice", role: "status", text: "3D view unavailable: WebGL is not supported or is disabled in this browser." }));
    view.dataset.webgl = "off";
  }
  const models = []; let nextId = 1;
  const draw = () => { if (v) v.render(); };
  const visibleModels = () => models.filter((m) => m.visible);

  // ---- styles ----
  function defaultStyle(model) {
    model.setStyle({}, { line: {} });
    model.setStyle(SCOPES.protein, { cartoon: { color: "spectrum" } });
    model.setStyle(SCOPES.ligands, { stick: { radius: 0.18, colorscheme: "greenCarbon" } });
    model.setStyle(SCOPES.waters, {});
  }
  const styleFor = (kind, scheme) => {
    const c = SCHEMES[scheme];
    return { cartoon: { cartoon: c }, stick: { stick: { radius: 0.16, ...c } }, line: { line: { ...c } }, sphere: { sphere: { scale: 0.3, ...c } }, hidden: {} }[kind];
  };
  const scope = el("select", { id: `${frames ? "tr" : "st"}-scope`, "aria-label": "Show" }, ...[["protein", "Protein"], ["ligands", "Ligands"], ["waters", "Waters"], ["all", "Everything"]].map(([k, t]) => option(k, t)));
  const style = el("select", { id: `${frames ? "tr" : "st"}-style`, "aria-label": "Style" }, ...[["cartoon", "Cartoon"], ["stick", "Sticks"], ["line", "Lines"], ["sphere", "Spheres"], ["surface", "Surface"], ["hidden", "Hidden"]].map(([k, t]) => option(k, t)));
  const scheme = el("select", { id: `${frames ? "tr" : "st"}-scheme`, "aria-label": "Color" }, ...[["chain", "Chain"], ["spectrum", "Spectrum"], ["element", "Element"], ["gray", "Gray"]].map(([k, t]) => option(k, t)));
  function apply() {
    if (!v) return;
    const sel = SCOPES[scope.value], k = style.value;
    if (k === "surface") {
      v.addSurface(window.$3Dmol.SurfaceType.VDW, { opacity: 0.75, ...SCHEMES[scheme.value] }, sel);
    } else {
      v.setStyle(sel, styleFor(k, scheme.value));
    }
    draw();
  }

  // ---- model list ----
  function renderList() {
    list.replaceChildren(...models.map((m) => el("li", { class: "wb-row", "data-model": m.id },
      el("label", {}, el("input", { type: "checkbox", checked: m.visible, "aria-label": `Show ${m.name}`, onchange: (e) => { m.visible = e.target.checked; if (v) { m.visible ? m.model.show() : m.model.hide(); draw(); } } }), " ", el("span", { class: "mono", text: m.name })),
      el("span", { class: "legend", text: `${m.atoms.toLocaleString("en-US")} atoms${m.frames > 1 ? `, ${m.frames} frames` : ""}` }),
      el("button", { class: "btn small", type: "button", text: "Remove", onclick: () => remove(m) }))));
  }
  function remove(m) {
    if (v) { v.removeModel(m.model); draw(); }
    models.splice(models.indexOf(m), 1);
    renderList();
    if (frames) resetFrames();
  }
  async function open(files) {
    for (const f of files) {
      const fmt = formats[extOf(f.name)];
      if (!fmt) { say(`${f.name}: format not supported. Use ${Object.keys(formats).map((x) => "." + x).join(", ")}.`); continue; }
      if (f.size > MAX_BYTES) { say(`${f.name}: larger than ${MAX_BYTES / 1e6} MB.`); continue; }
      let text;
      try { text = await readText(f); } catch (e) { say(`${f.name}: could not be read.`); continue; }
      if (!v) { say("3D view unavailable in this browser."); continue; }
      let model;
      try { model = frames ? v.addModelsAsFrames(text, fmt) : v.addModel(text, fmt); } catch (e) { say(`${f.name}: could not be parsed.`); continue; }
      const atoms = model.selectedAtoms({}).length;
      if (!atoms) { v.removeModel(model); say(`${f.name}: no atoms were found.`); continue; }
      const n = frames ? v.getNumFrames() : 1;
      if (frames && n < 2) { v.removeModel(model); say(`${f.name}: only one frame found. Open single structures in the molecular docking viewer.`); continue; }
      defaultStyle(model);
      models.push({ id: nextId++, name: f.name, fmt, atoms, frames: n, model, visible: true, text });
      say(`${f.name}: ${atoms.toLocaleString("en-US")} atoms${n > 1 ? `, ${n} frames` : ""}.`);
      if (frames) { startFrames(text, fmt, n); break; }
    }
    renderList();
    v?.zoomTo(); draw();
    view.dataset.shown = "1";
  }
  input.addEventListener("change", () => { open([...input.files]); input.value = ""; });

  // ---- selections: label, focus, highlight, delete ----
  const selText = el("input", { class: "mono", size: 18, id: `${frames ? "tr" : "st"}-sel`, placeholder: "A:790-800, LIG", autocomplete: "off", "aria-label": "Residue selection" });
  function onSelection(fn) {
    const specs = parseSelection(selText.value);
    if (!specs) { say("Selection not understood. Examples: A:790, A:790-800, LIG, A."); return; }
    if (!v) return;
    fn(specs); draw();
  }
  const countOf = (specs) => specs.reduce((n, s) => n + v.selectedAtoms(s).length, 0);
  const selectionActions = [
    ["Highlight", (specs) => { for (const s of specs) v.setStyle(s, { cartoon: { color: "spectrum" }, stick: { radius: 0.22, colorscheme: "Jmol" } }); say(`${countOf(specs)} atoms highlighted.`); }],
    ["Label", (specs) => { for (const s of specs) v.addResLabels(s, { fontSize: 11, backgroundOpacity: 0.6 }); say(`${countOf(specs)} atoms labeled.`); }],
    ["Focus", (specs) => { const n = countOf(specs); if (!n) { say("No atoms match."); return; } v.zoomTo(specs[0]); say(`${n} atoms in focus.`); }],
    ["Delete", (specs) => {
      let n = 0;
      for (const m of models) for (const s of specs) { const a = m.model.selectedAtoms(s); n += a.length; if (a.length) m.model.removeAtoms(a); }
      for (const m of models) m.atoms = m.model.selectedAtoms({}).length;
      renderList(); say(`${n} atoms deleted.`);
    }],
  ];
  const clearLabels = () => { v?.removeAllLabels(); draw(); };

  // ---- pocket ----
  const radius = el("input", { class: "num mono", type: "number", min: 1, max: 15, step: 0.5, value: 5, id: `${frames ? "tr" : "st"}-radius`, "aria-label": "Pocket radius in angstroms" });
  function pocket() {
    if (!v) return;
    const lig = SCOPES.ligands, r = Number(radius.value) || 5;
    const nlig = v.selectedAtoms(lig).length;
    if (!nlig) { say("No ligand atoms found."); return; }
    const sel = { byres: true, within: { distance: r, sel: lig }, not: { hetflag: true } };
    const atoms = v.selectedAtoms(sel);
    v.setStyle(sel, { cartoon: { color: "spectrum" }, stick: { radius: 0.16, colorscheme: "Jmol" } });
    const res = new Set(atoms.map((a) => `${a.chain}:${a.resn}${a.resi}`));
    say(`${res.size} residues within ${r} Å of the ligand: ${[...res].slice(0, 40).join(", ")}${res.size > 40 ? ", ..." : ""}`);
    v.zoomTo({ or: [lig] }); draw();
  }

  // ---- measuring ----
  let measuring = false, first = null; const shapes = [], measures = [];
  const atomName = (a) => `${a.chain || "-"}:${a.resn}${a.resi} ${a.atom}`;
  function onAtom(a) {
    if (!first) { first = a; say(`${atomName(a)} picked. Pick a second atom.`); return; }
    const d = Math.hypot(a.x - first.x, a.y - first.y, a.z - first.z);
    shapes.push(v.addLine({ start: { x: first.x, y: first.y, z: first.z }, end: { x: a.x, y: a.y, z: a.z }, dashed: true, color: "#ffd54a" }));
    shapes.push(v.addLabel(`${d.toFixed(2)} Å`, { position: { x: (a.x + first.x) / 2, y: (a.y + first.y) / 2, z: (a.z + first.z) / 2 }, fontSize: 12, backgroundColor: "#000000", backgroundOpacity: 0.7, fontColor: "#ffffff" }));
    measures.push(el("li", { class: "wb-row mono", text: `${atomName(first)} – ${atomName(a)}: ${d.toFixed(2)} Å` }));
    picks.replaceChildren(...measures);
    first = null; say(`${d.toFixed(2)} Å.`); draw();
  }
  const measureBtn = el("button", { class: "btn", type: "button", "aria-pressed": "false", id: `${frames ? "tr" : "st"}-measure`, text: "Measure distance", onclick: () => {
    measuring = !measuring; first = null;
    measureBtn.setAttribute("aria-pressed", String(measuring));
    if (v) v.setClickable({}, measuring, measuring ? onAtom : null);
    say(measuring ? "Pick two atoms." : "");
  } });
  const clearMeasures = () => { for (const s of shapes.splice(0)) { try { v.removeShape(s); } catch (e) { v.removeLabel(s); } } measures.length = 0; picks.replaceChildren(); first = null; draw(); };

  // ---- export ----
  const exportPdb = () => { if (!v || !models.length) return; saveBlob(new Blob([v.pdbData()], { type: "chemical/x-pdb" }), frames ? `frame_${frameNo + 1}.pdb` : "metis_edited.pdb"); };
  const exportPng = () => {
    if (!v) return;
    const a = el("a", { href: v.pngURI(), download: "metis_view.png" });
    document.body.append(a); a.click(); a.remove();
  };

  // ---- frames ----
  let frameNo = 0, timer = null, series = null;
  const slider = el("input", { type: "range", min: 0, max: 0, value: 0, id: "tr-frame", "aria-label": "Frame", disabled: true, "data-testid": "wb-slider" });
  const counter = el("span", { class: "mono", "data-testid": "wb-frame", text: "0 / 0" });
  const play = el("button", { class: "btn", type: "button", id: "tr-play", text: "Play", disabled: true, "data-testid": "wb-play" });
  const fps = el("select", { id: "tr-fps", "aria-label": "Frames per second" }, ...[2, 5, 10, 25, 50].map((n) => option(String(n), `${n} frames/s`)));
  fps.value = "10";
  const loop = el("input", { type: "checkbox", id: "tr-loop", checked: true });
  const total = () => (v ? v.getNumFrames() : 0);
  function setFrame(i) {
    frameNo = Math.max(0, Math.min(total() - 1, i));
    v.setFrame(frameNo); draw();
    slider.value = frameNo; counter.textContent = `${frameNo + 1} / ${total()}`;
    for (const m of charts.querySelectorAll(".wb-mark")) m.setAttribute("x1", m.dataset.w * frameNo / Math.max(1, total() - 1)), m.setAttribute("x2", m.dataset.w * frameNo / Math.max(1, total() - 1));
  }
  function stop() { clearInterval(timer); timer = null; play.textContent = "Play"; }
  function go() {
    stop();
    play.textContent = "Pause";
    timer = setInterval(() => {
      if (frameNo >= total() - 1) { if (loop.checked) setFrame(0); else stop(); return; }
      setFrame(frameNo + 1);
    }, 1000 / Number(fps.value));
  }
  play.addEventListener("click", () => (timer ? stop() : go()));
  fps.addEventListener("change", () => { if (timer) go(); });
  slider.addEventListener("input", () => { stop(); setFrame(Number(slider.value)); });
  function resetFrames() {
    stop(); slider.disabled = play.disabled = !models.length; slider.max = Math.max(0, total() - 1);
    counter.textContent = models.length ? `1 / ${total()}` : "0 / 0"; charts.replaceChildren(); series = null; frameNo = 0;
  }
  function startFrames(text, fmt, n) {
    resetFrames(); slider.disabled = play.disabled = false; slider.max = n - 1; setFrame(0);
    if (fmt === "pdb") { const f = pdbFrames(text); if (f.length === n && f[0].length >= 3 && f.every((x) => x.length === f[0].length)) drawCharts(f); }
  }
  function drawCharts(f) {
    const rmsd = f.map((x) => fittedRmsd(f[0], x)), rg = f.map(radiusOfGyration);
    charts.replaceChildren(chart("Cα RMSD to frame 1 (Å)", rmsd), chart("Cα radius of gyration (Å)", rg));
  }
  function chart(title, ys) {
    const W = 300, H = 90, pad = 4, lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
    const pts = ys.map((y, i) => `${(W * i / Math.max(1, ys.length - 1)).toFixed(1)},${(H - pad - (H - 2 * pad) * (y - lo) / span).toFixed(1)}`).join(" ");
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "wb-chart", role: "img", "aria-label": `${title}: ${lo.toFixed(2)} to ${hi.toFixed(2)}` },
      svg("polyline", { points: pts, fill: "none", stroke: "currentColor", "stroke-width": 1.5 }),
      svg("line", { class: "wb-mark", "data-w": W, x1: 0, x2: 0, y1: 0, y2: H, stroke: "#ffd54a", "stroke-width": 1 }));
    s.addEventListener("click", (e) => { const r = s.getBoundingClientRect(); stop(); setFrame(Math.round((e.clientX - r.left) / r.width * (total() - 1))); });
    return el("div", { class: "wb-chartbox" }, el("div", { class: "legend", text: title }), s,
      el("div", { class: "legend mono", text: `min ${lo.toFixed(2)}  max ${hi.toFixed(2)}  last ${ys[ys.length - 1].toFixed(2)}` }));
  }

  // ---- layout ----
  const row = (...kids) => el("div", { class: "inline" }, ...kids);
  const controls = el("div", { class: "wb-controls" },
    el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: frames ? "Trajectory file (.pdb, .xyz)" : "Open files" })), row(labeled(frames ? "Multi-model file" : "Structures", input)), list),
    frames ? el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: "Playback" })), row(play, counter), row(slider), row(labeled("Speed", fps), el("label", {}, loop, " Loop"))) : null,
    el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: "Display" })),
      row(labeled("Show", scope), labeled("Style", style), labeled("Color", scheme), el("button", { class: "btn", type: "button", text: "Apply", onclick: apply }),
        el("button", { class: "btn", type: "button", text: "Remove surfaces", onclick: () => { v?.removeAllSurfaces(); draw(); } }))),
    el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: "Selection" })),
      row(labeled("Residues", selText)),
      row(...selectionActions.map(([t, fn]) => el("button", { class: "btn", type: "button", text: t, onclick: () => onSelection(fn) })), el("button", { class: "btn", type: "button", text: "Clear labels", onclick: clearLabels }))),
    el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: "Pocket" })), row(labeled("Radius (Å)", radius), el("button", { class: "btn", type: "button", text: "Show pocket residues", onclick: pocket }))),
    el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: "Measure" })), row(measureBtn, el("button", { class: "btn", type: "button", text: "Clear", onclick: clearMeasures })), picks),
    el("fieldset", { class: "bare" }, el("legend", {}, el("b", { text: "Export" })), row(el("button", { class: "btn", type: "button", text: frames ? "Save frame (PDB)" : "Download PDB", onclick: exportPdb }), el("button", { class: "btn", type: "button", text: "Save image", onclick: exportPng }))),
    msg);
  host.replaceChildren(el("div", { class: "wb" }, controls, el("div", { class: "wb-main" }, el("div", { class: "viewer-wrap" }, view), charts)));
  if (frames) resetFrames();
  return { open, models, view };
}
