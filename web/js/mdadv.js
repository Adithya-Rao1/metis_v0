// MD preparation, advanced mode: structure edits and a protocol editor. The model is a plain object in the shape the API
// takes (backend/mdprep/advanced.py AdvancedSpec); the form edits it, getSpec() returns only what differs from the standard.
// Text typed by the user only ever goes into input values or textContent.
import { el } from "./chrome.js";
import { SharedViewer } from "./viewer.js";

const STATES = ["HID", "HIE", "HIP", "ASP", "ASH", "GLU", "GLH", "LYS", "LYN", "CYS", "CYM"];
const TARGETS = ["ALA", "ARG", "ASN", "ASP", "GLN", "GLU", "GLY", "HIS", "ILE", "LEU", "LYS", "MET", "PHE", "SER", "THR", "TRP", "TYR", "VAL"];
const IONS = ["ZN", "MG", "CA", "MN", "NA", "K", "CL"];
const DEFAULT_PROTOCOL = {
  em: { steps: 10000, emtol: 500, restraint_fc: 1000 },
  equil: null,
  prod: { ns: null, dt_fs: 2, restraint_fc: 0 },
  thermostat: { type: "v-rescale", tau_t_ps: 1.0 },
  barostat: { type: "c-rescale", tau_p_ps: 5.0, pressure_bar: 1.0 },
  restraints: { selection: "heavy" },
  output: { xtc_every_ps: 50, energy_every_ps: 2 },
  temperature: null, seed: 20260101, mdp_overrides: {},
};
const STANDARD_EQUIL = [
  { ns: 0.1, ensemble: "NVT", restraint_fc: 1000 }, { ns: 0.2, ensemble: "NPT", restraint_fc: 1000 },
  { ns: 0.2, ensemble: "NPT", restraint_fc: 200 }, { ns: 2, ensemble: "NPT", restraint_fc: 100 }, { ns: 5, ensemble: "NPT", restraint_fc: 50 },
];
const clone = (x) => JSON.parse(JSON.stringify(x));
const LEGAL = { HIS: ["HID", "HIE", "HIP"], ASP: ["ASP", "ASH"], GLU: ["GLU", "GLH"], LYS: ["LYS", "LYN"], CYS: ["CYS", "CYM"] };
const WATER = new Set(["HOH", "WAT", "DOD"]);
const AMINO = new Set([...TARGETS, "CYS", "PRO"]);
const C = { chain: "#98a3ae", prot: "#e08a3c", mut: "#5fb36b", ss: "#e6d34a", sel: "#6aa5e6", water: "#7fd4e8", ion: "#c47ad6" };

function field(label, input, hint) {
  return el("label", { class: "adv-field" }, el("span", { text: label }), input, hint ? el("span", { class: "legend", text: hint }) : null);
}
function num(value, set, { min, max, step = "any", nullable = false, placeholder = "" } = {}) {
  const i = el("input", { type: "number", class: "num mono", min, max, step, placeholder, value: value ?? "" });
  i.addEventListener("input", () => set(i.value === "" ? (nullable ? null : undefined) : Number(i.value)));
  return i;
}
function text(value, set, size = 5, placeholder = "") {
  const i = el("input", { class: "mono", size, maxlength: 4, placeholder, value: value ?? "", autocomplete: "off" });
  i.addEventListener("input", () => set(i.value.trim()));
  return i;
}
function select(options, value, set, label) {
  const s = el("select", { "aria-label": label }, options.map((o) => el("option", { value: Array.isArray(o) ? o[0] : o, text: Array.isArray(o) ? o[1] : o })));
  s.value = value;
  s.addEventListener("change", () => set(s.value));
  return s;
}

export function initAdvanced(host, { protocolOnly = false } = {}) {
  let model = { protonation: [], disulfides: { mode: "auto", pairs: [] }, water: { mode: "none", radius_A: 5 }, ions: [], termini: [], mutations: [], protocol: null };
  const rowBtn = (label, fn) => el("button", { class: "btn small", type: "button", text: label, onclick: fn });
  const list = (rows, make, add, addLabel) => el("div", { class: "adv-list" },
    rows.map((r, i) => el("div", { class: "inline" }, make(r), rowBtn("Remove", () => { rows.splice(i, 1); render(); }))),
    rowBtn(addLabel, () => { rows.push(add()); render(); }));

  // ---- 3D editor: click a residue in the structure to edit it; every choice is drawn back onto the structure ----
  const pkaList = el("div", { class: "adv-pka", id: "adv-pka", "aria-live": "polite" });
  const view = el("div", { class: "adv-view", id: "adv-view", role: "img", "aria-label": "3D view of the structure being edited" });
  const card = el("div", { class: "adv-sel", id: "adv-sel", "aria-live": "polite" });
  const goto = el("input", { class: "mono", id: "adv-goto", size: 7, placeholder: "A42", "aria-label": "Residue to select, chain then number", autocomplete: "off" });
  const gotoBtn = el("button", { class: "btn small", type: "button", id: "adv-goto-btn", text: "Select residue", onclick: () => {
    const m = goto.value.trim().match(/^([A-Za-z0-9]{1,4}?)(-?\d+)$/);
    const a = m && atoms.find((x) => x.chain === m[1] && x.resi === Number(m[2]) && !WATER.has(x.resn));
    if (a) pickResidue({ ...a }); else card.prepend(el("p", { class: "legend", role: "alert", text: "That residue is not in the structure." }));
  } });
  const viewBox = el("div", { class: "adv-3d", id: "adv-3d", hidden: true }, view, el("div", { class: "inline" }, goto, gotoBtn), card, pkaList,
    el("p", { class: "legend", id: "adv-legend", text: "Click a residue or ion to edit it. Each edit is labelled on the structure. Disulfides are drawn as bars, kept ions as large spheres, kept waters as small spheres." }));
  let gl = null, atoms = [], sel = null, pending = null, has3d = false;
  let pka = new Map(), endFacts = new Map(), phValue = 7;  // from the server (PROPKA) once its check has finished


  const resKey = (a) => `${a.chain}${a.resi}`;
  const lookup = (chain, resi) => atoms.find((a) => a.chain === chain && a.resi === resi);
  function ssFromGeometry() {
    const sg = atoms.filter((a) => a.resn === "CYS" && a.atom === "SG" && !a.hetflag), out = [];
    const used = new Set();
    for (let i = 0; i < sg.length; i++) for (let j = i + 1; j < sg.length; j++) {
      const d = Math.hypot(sg[i].x - sg[j].x, sg[i].y - sg[j].y, sg[i].z - sg[j].z);
      if (d <= 2.5 && !used.has(i) && !used.has(j)) { used.add(i); used.add(j); out.push([sg[i], sg[j]]); }
    }
    return out.map(([a, b]) => [{ chain: a.chain, resnum: a.resi }, { chain: b.chain, resnum: b.resi }]);
  }
  function ssPairs() { return model.disulfides.mode === "explicit" ? model.disulfides.pairs : model.disulfides.mode === "auto" ? ssFromGeometry() : []; }
  function ensureExplicit() {
    if (model.disulfides.mode === "auto") model.disulfides = { mode: "explicit", pairs: ssFromGeometry() };
    else if (model.disulfides.mode === "none") model.disulfides = { mode: "explicit", pairs: [] };
  }
  function waterShown(a) {
    if (model.water.mode === "all") return true;
    if (model.water.mode !== "near_ligand") return false;
    const r = model.water.radius_A;
    return atoms.some((l) => l.hetflag && !WATER.has(l.resn) && !(l.resn.length <= 2) && l.elem !== "H" && Math.hypot(l.x - a.x, l.y - a.y, l.z - a.z) <= r);
  }
  function restyle() {
    if (!gl || !gl.ok) return;
    const v = gl.v;
    v.removeAllLabels(); v.removeAllShapes();
    v.setStyle({}, {});
    v.setStyle({ hetflag: false }, { cartoon: { color: C.chain, opacity: 0.85 } });
    v.setStyle({ hetflag: true }, { stick: { radius: 0.18, colorscheme: "greenCarbon" } });
    v.setStyle({ hetflag: false, resn: "CYS", atom: ["SG", "CB"] }, { stick: { radius: 0.12, color: C.ss } });
    for (const a of atoms) {
      if (WATER.has(a.resn)) { if (a.atom === "O" && waterShown(a)) v.setStyle({ serial: a.serial }, { sphere: { radius: 0.35, color: C.water } }); else v.setStyle({ serial: a.serial }, {}); }
      else if (a.hetflag && a.resn.length <= 2 && a.elem !== "C") {  // ions: kept ones are large, the rest small and grey
        const kept = model.ions.includes(a.resn.trim().toUpperCase());
        v.setStyle({ serial: a.serial }, { sphere: { radius: kept ? 0.9 : 0.4, color: kept ? C.ion : "#6b7580", opacity: kept ? 1 : 0.7 } });
      }
    }
    const mark = (chain, resi, color, text) => {
      v.setStyle({ chain, resi }, { cartoon: { color: C.chain, opacity: 0.85 }, stick: { radius: 0.2, color } });
      v.addLabel(text, { position: lookup(chain, resi) || { x: 0, y: 0, z: 0 }, fontSize: 11, backgroundColor: "#1b2026", backgroundOpacity: 0.75, fontColor: color, showBackground: true });
    };
    for (const r of model.protonation) mark(r.chain, r.resnum, C.prot, `${r.chain}${r.resnum} ${r.state}`);
    for (const r of model.mutations) mark(r.chain, r.resnum, C.mut, `${r.chain}${r.resnum} to ${r.to}`);
    for (const [a, b] of ssPairs()) {
      const sa = atoms.find((x) => x.chain === a.chain && x.resi === a.resnum && x.atom === "SG");
      const sb = atoms.find((x) => x.chain === b.chain && x.resi === b.resnum && x.atom === "SG");
      if (sa && sb) v.addCylinder({ start: { x: sa.x, y: sa.y, z: sa.z }, end: { x: sb.x, y: sb.y, z: sb.z }, radius: 0.18, color: C.ss, fromCap: 1, toCap: 1 });
    }
    for (const t of model.termini) for (const end of ["n", "c"]) if (t[end] !== "auto") {
      const ends = chainEnds()[t.chain]; const at = ends && lookup(t.chain, end === "n" ? ends[0] : ends[1]);
      if (at) v.addLabel(`${end.toUpperCase()}: ${t[end]}`, { position: at, fontSize: 11, backgroundColor: "#1b2026", backgroundOpacity: 0.75, fontColor: C.sel, showBackground: true });
    }
    if (sel) v.setStyle({ chain: sel.chain, resi: sel.resi }, { cartoon: { color: C.chain, opacity: 0.85 }, stick: { radius: 0.22, color: C.sel } });
    v.render();
  }
  function chainEnds() {
    const ends = {};
    for (const a of atoms) if (!a.hetflag) { const e = ends[a.chain] || (ends[a.chain] = [a.resi, a.resi]); e[0] = Math.min(e[0], a.resi); e[1] = Math.max(e[1], a.resi); }
    return ends;
  }
  const setOrAdd = (list, key, entry) => { const i = list.findIndex((x) => x.chain === key.chain && x.resnum === key.resnum); if (i >= 0) list[i] = entry; else list.push(entry); };
  const dropFrom = (list, key) => { const i = list.findIndex((x) => x.chain === key.chain && x.resnum === key.resnum); if (i >= 0) list.splice(i, 1); };
  function pickResidue(a) {
    if (pending && a && a.resn === "CYS" && !a.hetflag && resKey(a) !== pending) {  // second cysteine of a new disulfide
      const first = lookup(pending[0], pending[1]);
      ensureExplicit();
      const pr = [{ chain: first.chain, resnum: first.resi }, { chain: a.chain, resnum: a.resi }];
      if (!model.disulfides.pairs.some((q) => JSON.stringify(q) === JSON.stringify(pr))) model.disulfides.pairs.push(pr);
      pending = null; sel = a; render(); return;
    }
    pending = null; sel = a; render();
  }
  function selectionCard() {
    card.replaceChildren();
    if (!sel) { card.append(el("p", { class: "legend", text: "No residue selected." })); return; }
    const a = sel, key = { chain: a.chain, resnum: a.resi }, name = `${a.chain}${a.resi} ${a.resn}`;
    card.append(el("b", { text: name }));
    const info = pka.get(`${a.chain}${a.resi}`);
    if (info) card.append(el("p", { class: "legend", text: `PROPKA pKa ${info.pka.toFixed(2)} (usual ${info.model_pka.toFixed(2)}): at pH ${phValue} the tool uses ${info.state}.${info.shifted ? " This value is shifted from normal." : ""}` }));
    const rows = [];
    const act = (label, fn) => el("button", { class: "btn small", type: "button", text: label, onclick: () => { fn(); render(); } });
    if (a.hetflag && a.resn.length <= 2 && a.elem !== "C") {
      const ion = a.resn.trim().toUpperCase(), kept = model.ions.includes(ion);
      if (IONS.includes(ion)) rows.push(act(kept ? `Do not keep ${ion}` : `Keep ${ion} in the system`, () => { model.ions = kept ? model.ions.filter((x) => x !== ion) : [...model.ions, ion]; }));
      else rows.push(el("span", { class: "legend", text: `${ion} cannot be kept (not on the supported list).` }));
    } else if (WATER.has(a.resn)) {
      rows.push(el("span", { class: "legend", text: "Waters are kept by rule (none, near the ligand, or all), set below." }));
    } else if (!a.hetflag && AMINO.has(a.resn)) {
      const cur = model.protonation.find((x) => x.chain === a.chain && x.resnum === a.resi);
      if (LEGAL[a.resn]) {
        const s = pickList(LEGAL[a.resn], cur ? cur.state : LEGAL[a.resn][0], "Protonation state");
        rows.push(el("span", { text: "Protonation " }), s, act("Set", () => setOrAdd(model.protonation, key, { ...key, state: s.value })));
        if (cur) rows.push(act("Reset", () => dropFrom(model.protonation, key)));
      }
      const mut = model.mutations.find((x) => x.chain === a.chain && x.resnum === a.resi);
      const t = pickList(TARGETS.filter((x) => x !== a.resn), mut ? mut.to : "ALA", "Mutate to");
      rows.push(el("span", { text: " Mutate to " }), t, act("Set", () => { if (model.mutations.length >= 5 && !mut) return; setOrAdd(model.mutations, key, { ...key, to: t.value }); }));
      if (mut) rows.push(act("Undo mutation", () => dropFrom(model.mutations, key)));
      if (a.resn === "CYS") {
        const bonded = ssPairs().some(([p, q]) => (p.chain === a.chain && p.resnum === a.resi) || (q.chain === a.chain && q.resnum === a.resi));
        if (bonded) rows.push(act("Break disulfide", () => {
          ensureExplicit();
          model.disulfides.pairs = model.disulfides.pairs.filter(([p, q]) => !((p.chain === a.chain && p.resnum === a.resi) || (q.chain === a.chain && q.resnum === a.resi)));
          if (!model.disulfides.pairs.length) model.disulfides = { mode: "none", pairs: [] };
        }));
        else rows.push(act("Bond to another cysteine", () => { pending = [a.chain, a.resi]; }));
      }
      const ends = chainEnds()[a.chain];
      if (ends && (a.resi === ends[0] || a.resi === ends[1])) {
        const end = a.resi === ends[0] ? "n" : "c", t0 = model.termini.find((x) => x.chain === a.chain) || { chain: a.chain, n: "auto", c: "auto" };
        const s = pickList([["auto", "Auto"], ["charged", "Charged"], ["cap", end === "n" ? "Cap (ACE)" : "Cap (NME)"]], t0[end], "Chain end handling");
        const e = endFacts.get(a.chain), missing = e && (end === "n" ? e.n_truncated : e.c_truncated);
        if (e) card.append(el("p", { class: "legend", text: `This end is ${missing ? "missing residues in the structure, so by default it is capped" : "a native end, so by default it stays charged"}.` }));
        rows.push(el("span", { text: ` ${end.toUpperCase()}-terminus of chain ${a.chain} ` }), s, act("Set", () => {
          const i = model.termini.findIndex((x) => x.chain === a.chain); const n = { ...t0, [end]: s.value };
          if (i >= 0) model.termini[i] = n; else model.termini.push(n);
        }));
      }
    }
    card.append(el("div", { class: "inline" }, rows));
    if (pending) card.append(el("p", { class: "legend", role: "status", text: "Now click the second cysteine." }));
  }
  const pickList = (opts, value, label) => { const s = el("select", { "aria-label": label }, opts.map((o) => el("option", { value: Array.isArray(o) ? o[0] : o, text: Array.isArray(o) ? o[1] : o }))); s.value = value; return s; };

  function pkaPanel() {
    pkaList.replaceChildren();
    const shifted = [...pka.values()].filter((r) => r.shifted);
    if (!pka.size) return;
    pkaList.append(el("p", { class: "legend", text: shifted.length ? `Residues whose pKa is shifted from normal (pH ${phValue}). Select one to see what the tool will do:` : "No titratable residue has a notably shifted pKa." }),
      el("div", { class: "inline" }, shifted.slice(0, 40).map((r) => el("button", { class: "btn small", type: "button", text: `${r.chain}${r.resnum} ${r.resname} ${r.pka.toFixed(1)}`,
        onclick: () => { const a = atoms.find((x) => x.chain === r.chain && x.resi === r.resnum); if (a) pickResidue({ ...a }); } }))));
  }
  function setPka(res) {
    pka = new Map((res.titratable || []).map((r) => [`${r.chain}${r.resnum}`, r]));
    endFacts = new Map((res.termini || []).map((t) => [t.chain, t]));
    phValue = res.ph ?? 7;
    pkaPanel(); if (sel) selectionCard();
  }

  function parseAtoms() {
    atoms = gl.v.selectedAtoms({}).map((a) => ({ serial: a.serial, chain: a.chain, resi: a.resi, resn: (a.resn || "").trim(), atom: (a.atom || "").trim(), elem: a.elem, hetflag: !!a.hetflag, x: a.x, y: a.y, z: a.z }));
  }
  function setStructure(pdbText) {
    has3d = true;
    viewBox.hidden = false;
    if (!gl) gl = new SharedViewer(view);
    if (!gl.ok) return;
    gl.v.removeAllModels();
    gl.v.addModel(pdbText, "pdb");
    parseAtoms();
    gl.v.setClickable({}, true, (atom) => { const a = atoms.find((x) => x.serial === atom.serial); if (a) pickResidue({ ...a }); });
    gl.v.zoomTo();
    sel = null; render();
  }

  function structure() {
    const m = model;
    const pairText = m.disulfides.pairs.map((p) => `${p[0].chain}${p[0].resnum}-${p[1].chain}${p[1].resnum}`).join("\n");
    const pairs = el("textarea", { class: "mono", rows: 3, cols: 20, placeholder: "A12-A45", "aria-label": "Disulfide pairs" });
    pairs.value = pairText;
    pairs.addEventListener("input", () => {
      m.disulfides.pairs = pairs.value.split(/[\n,;]+/).map((s) => s.trim().match(/^([A-Za-z0-9]{1,4}?)(-?\d+)-([A-Za-z0-9]{1,4}?)(-?\d+)$/)).filter(Boolean)
        .map((x) => [{ chain: x[1], resnum: Number(x[2]) }, { chain: x[3], resnum: Number(x[4]) }]);
    });
    return el("div", {},
      viewBox,
      el("h3", { text: "Protonation states" }),
      el("p", { class: "legend", text: "Override the state PROPKA chose for a residue (PDB numbering). Hydrogens are rebuilt from the new state." }),
      list(m.protonation, (r) => [text(r.chain, (v) => (r.chain = v), 3, "A"), num(r.resnum, (v) => (r.resnum = v), { step: 1 }), select(STATES, r.state, (v) => (r.state = v), "Protonation state")],
        () => ({ chain: "A", resnum: 1, state: "HID" }), "Add residue"),
      el("h3", { text: "Disulfide bonds" }),
      field("Bonds", select([["auto", "Detect from geometry"], ["none", "No disulfides"], ["explicit", "I will list them"]], m.disulfides.mode, (v) => { m.disulfides.mode = v; render(); })),
      m.disulfides.mode === "explicit" ? field("Pairs, one per line", pairs, "Sulfur atoms must be within 3.2 A.") : null,
      el("h3", { text: "Crystal waters and ions" }),
      field("Waters to keep", select([["none", "None"], ["near_ligand", "Within a distance of the ligand"], ["all", "All in the chosen chains"]], m.water.mode, (v) => { m.water.mode = v; render(); })),
      m.water.mode === "near_ligand" ? field("Distance (A)", num(m.water.radius_A, (v) => (m.water.radius_A = v), { min: 2, max: 12, step: 0.5 })) : null,
      el("div", { class: "inline" }, el("span", { text: "Ions to keep" }), IONS.map((ion) => {
        const c = el("input", { type: "checkbox" }); c.checked = m.ions.includes(ion);
        c.addEventListener("change", () => { m.ions = IONS.filter((x) => (x === ion ? c.checked : m.ions.includes(x))); });
        return el("label", { class: "adv-chk" }, c, ` ${ion}`);
      })),
      el("p", { class: "legend", text: "Kept ions are plain charged spheres here; coordination to the protein is not modelled." }),
      el("h3", { text: "Chain ends" }),
      el("p", { class: "legend", text: "Auto caps ends that are missing in the structure. Charged leaves a native end; Cap adds ACE or NME." }),
      list(m.termini, (r) => [text(r.chain, (v) => (r.chain = v), 3, "A"), el("span", { text: "N" }), select([["auto", "Auto"], ["charged", "Charged"], ["cap", "Cap"]], r.n, (v) => (r.n = v), "N-terminus"),
        el("span", { text: "C" }), select([["auto", "Auto"], ["charged", "Charged"], ["cap", "Cap"]], r.c, (v) => (r.c = v), "C-terminus")], () => ({ chain: "A", n: "auto", c: "auto" }), "Add chain"),
      el("h3", { text: "Point mutations" }),
      el("p", { class: "legend", text: "The new side chain is modelled, not measured. Up to 5." }),
      list(m.mutations, (r) => [text(r.chain, (v) => (r.chain = v), 3, "A"), num(r.resnum, (v) => (r.resnum = v), { step: 1 }), el("span", { text: "to" }), select(TARGETS, r.to, (v) => (r.to = v), "Mutate to")],
        () => ({ chain: "A", resnum: 1, to: "ALA" }), "Add mutation"));
  }

  function protocol() {
    const custom = el("input", { type: "checkbox" }); custom.checked = !!model.protocol;
    custom.addEventListener("change", () => { model.protocol = custom.checked ? clone(DEFAULT_PROTOCOL) : null; render(); });
    const top = el("label", { class: "adv-chk" }, custom, " Customise the protocol");
    const p = model.protocol;
    if (!p) return el("div", {}, top, el("p", { class: "legend", text: "Off: the standard five-stage equilibration and production run." }));
    const eqCustom = el("input", { type: "checkbox" }); eqCustom.checked = !!p.equil;
    eqCustom.addEventListener("change", () => { p.equil = eqCustom.checked ? clone(STANDARD_EQUIL) : null; render(); });
    const overrides = el("textarea", { class: "mono", rows: 3, cols: 26, placeholder: "nstcomm = 100", "aria-label": "MDP overrides" });
    overrides.value = Object.entries(p.mdp_overrides).map(([k, v]) => `${k} = ${v}`).join("\n");
    overrides.addEventListener("input", () => {
      p.mdp_overrides = {};
      for (const ln of overrides.value.split("\n")) { const m = ln.match(/^\s*([A-Za-z0-9_-]+)\s*=\s*(\S+)\s*$/); if (m) p.mdp_overrides[m[1]] = m[2]; }
    });
    return el("div", {}, top,
      el("h3", { text: "Minimization" }),
      el("div", { class: "inline" }, field("Steps", num(p.em.steps, (v) => (p.em.steps = v), { min: 100, max: 50000, step: 100 })),
        field("Tolerance (kJ/mol/nm)", num(p.em.emtol, (v) => (p.em.emtol = v), { min: 10, max: 5000 })), field("Restraint", num(p.em.restraint_fc, (v) => (p.em.restraint_fc = v), { min: 0, max: 5000, step: 10 }))),
      el("h3", { text: "Equilibration" }),
      el("label", { class: "adv-chk" }, eqCustom, " Define my own stages (otherwise the standard five)"),
      p.equil ? list(p.equil, (s) => [field("ns", num(s.ns, (v) => (s.ns = v), { min: 0.001, max: 20, step: 0.01 })), select(["NVT", "NPT"], s.ensemble, (v) => (s.ensemble = v), "Ensemble"),
        field("Restraint", num(s.restraint_fc, (v) => (s.restraint_fc = v), { min: 0, max: 5000, step: 10 }))], () => ({ ns: 0.5, ensemble: "NPT", restraint_fc: 100 }), "Add stage") : null,
      el("h3", { text: "Production" }),
      el("div", { class: "inline" }, field("Length (ns, blank: as above)", num(p.prod.ns, (v) => (p.prod.ns = v), { min: 0.001, max: 2000, nullable: true })),
        field("Time step", select([["2", "2 fs"], ["1", "1 fs"]], String(p.prod.dt_fs), (v) => (p.prod.dt_fs = Number(v)))),
        field("Restraint", num(p.prod.restraint_fc, (v) => (p.prod.restraint_fc = v), { min: 0, max: 1000, step: 10 }))),
      el("h3", { text: "Thermostat and barostat" }),
      el("div", { class: "inline" }, field("Thermostat", select([["v-rescale", "V-rescale"], ["nose-hoover", "Nose-Hoover"]], p.thermostat.type, (v) => (p.thermostat.type = v))),
        field("tau_t (ps)", num(p.thermostat.tau_t_ps, (v) => (p.thermostat.tau_t_ps = v), { min: 0.1, max: 10, step: 0.1 })),
        field("Temperature (K, blank: as above)", num(p.temperature, (v) => (p.temperature = v), { min: 250, max: 400, nullable: true }))),
      el("div", { class: "inline" }, field("Barostat in production", select([["c-rescale", "C-rescale"], ["parrinello-rahman", "Parrinello-Rahman"]], p.barostat.type, (v) => (p.barostat.type = v))),
        field("tau_p (ps)", num(p.barostat.tau_p_ps, (v) => (p.barostat.tau_p_ps = v), { min: 1, max: 20, step: 0.5 })),
        field("Pressure (bar)", num(p.barostat.pressure_bar, (v) => (p.barostat.pressure_bar = v), { min: 0.5, max: 10, step: 0.1 }))),
      el("h3", { text: "Restraints and output" }),
      el("div", { class: "inline" }, field("Restrain", select([["heavy", "Heavy atoms"], ["backbone", "Protein backbone"], ["ligand_heavy", "Ligand heavy atoms"], ["none", "Nothing"]], p.restraints.selection, (v) => (p.restraints.selection = v))),
        field("Save frame every (ps)", num(p.output.xtc_every_ps, (v) => (p.output.xtc_every_ps = v), { min: 1, max: 1000 })),
        field("Energies every (ps)", num(p.output.energy_every_ps, (v) => (p.output.energy_every_ps = v), { min: 0.2, max: 100 })),
        field("Random seed", num(p.seed, (v) => (p.seed = v), { min: 1, max: 2147483647, step: 1 }))),
      el("h3", { text: "Other MDP settings" }),
      el("p", { class: "legend", text: "One per line. Only a short list of keys is accepted (cutoffs, PME order, LINCS, nstcomm); anything else is refused." }),
      overrides);
  }

  let render = function () {};
  function renderForm() {
    host.replaceChildren(
      el("p", { class: "legend", text: "Optional. Everything left at its default keeps the standard preparation." }),
      el("div", { class: protocolOnly ? "" : "adv-cols" }, protocolOnly ? null : el("div", {}, el("h2", { text: "Structure" }), structure()), el("div", {}, el("h2", { text: "Protocol" }), protocol())),
      protocolOnly ? null : el("div", { class: "inline" }, rowBtn("Save recipe", () => {
        const blob = new Blob([JSON.stringify({ advanced: getSpec() || {} }, null, 1)], { type: "application/json" });
        const a = el("a", { href: URL.createObjectURL(blob), download: "metis_recipe.json" }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      }), el("label", { class: "btn small" }, "Load recipe", Object.assign(el("input", { type: "file", accept: ".json", class: "sr", "aria-label": "Load recipe" }), {
        onchange: async (ev) => { try { setSpec(JSON.parse(await ev.target.files[0].text()).advanced); } catch { /* an unreadable file changes nothing */ } },
      }))));
  }

  render = function () { renderForm(); if (has3d) { pkaPanel(); selectionCard(); if (gl && gl.ok) gl.v.resize(); restyle(); } };

  function getSpec() {
    const m = model, out = {};
    if (m.protonation.length) out.protonation = clone(m.protonation);
    if (m.disulfides.mode !== "auto") out.disulfides = m.disulfides.mode === "explicit" ? clone(m.disulfides) : { mode: "none", pairs: [] };
    if (m.water.mode !== "none") out.water = clone(m.water);
    if (m.ions.length) out.ions = [...m.ions];
    const termini = m.termini.filter((t) => t.n !== "auto" || t.c !== "auto");
    if (termini.length) out.termini = clone(termini);
    if (m.mutations.length) out.mutations = clone(m.mutations);
    if (m.protocol) {
      const p = clone(m.protocol);
      if (!p.equil) delete p.equil;
      if (p.prod.ns == null) delete p.prod.ns;
      if (p.temperature == null) delete p.temperature;
      out.protocol = p;
    }
    return Object.keys(out).length ? out : null;
  }

  function setSpec(s) {
    const d = s && typeof s === "object" ? s : {};
    model = { protonation: d.protonation || [], disulfides: { mode: "auto", pairs: [], ...(d.disulfides || {}) }, water: { mode: "none", radius_A: 5, ...(d.water || {}) },
      ions: d.ions || [], termini: d.termini || [], mutations: d.mutations || [], protocol: d.protocol ? { ...clone(DEFAULT_PROTOCOL), ...d.protocol } : null };
    render();
  }

  render();
  return { getSpec, setSpec, setStructure, setPka, refresh: () => render() };
}
