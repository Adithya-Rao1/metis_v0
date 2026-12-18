// MD preparation, advanced mode: structure edits and a protocol editor. The model is a plain object in the shape the API
// takes (backend/mdprep/advanced.py AdvancedSpec); the form edits it, getSpec() returns only what differs from the standard.
// Text typed by the user only ever goes into input values or textContent.
import { el } from "./chrome.js";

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
function select(options, value, set) {
  const s = el("select", {}, options.map((o) => el("option", { value: Array.isArray(o) ? o[0] : o, text: Array.isArray(o) ? o[1] : o })));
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
      el("h3", { text: "Protonation states" }),
      el("p", { class: "legend", text: "Override the state PROPKA chose for a residue (PDB numbering). Hydrogens are rebuilt from the new state." }),
      list(m.protonation, (r) => [text(r.chain, (v) => (r.chain = v), 3, "A"), num(r.resnum, (v) => (r.resnum = v), { step: 1 }), select(STATES, r.state, (v) => (r.state = v))],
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
      list(m.termini, (r) => [text(r.chain, (v) => (r.chain = v), 3, "A"), el("span", { text: "N" }), select([["auto", "Auto"], ["charged", "Charged"], ["cap", "Cap"]], r.n, (v) => (r.n = v)),
        el("span", { text: "C" }), select([["auto", "Auto"], ["charged", "Charged"], ["cap", "Cap"]], r.c, (v) => (r.c = v))], () => ({ chain: "A", n: "auto", c: "auto" }), "Add chain"),
      el("h3", { text: "Point mutations" }),
      el("p", { class: "legend", text: "The new side chain is modelled, not measured. Up to 5." }),
      list(m.mutations, (r) => [text(r.chain, (v) => (r.chain = v), 3, "A"), num(r.resnum, (v) => (r.resnum = v), { step: 1 }), el("span", { text: "to" }), select(TARGETS, r.to, (v) => (r.to = v))],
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
      p.equil ? list(p.equil, (s) => [field("ns", num(s.ns, (v) => (s.ns = v), { min: 0.001, max: 20, step: 0.01 })), select(["NVT", "NPT"], s.ensemble, (v) => (s.ensemble = v)),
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

  function render() {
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
  return { getSpec, setSpec };
}
