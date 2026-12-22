// Force-field pickers for the system form: protein, water and ligand sets from GET /mdprep/forcefields.
import { el } from "./chrome.js";
import { authed, get } from "./api.js";

const FIELDS = [["protein", "Protein", "protein_ff"], ["water", "Water", "water_model"], ["ligand", "Ligand", "ligand_ff"]];

export async function initForcefields(host) {
  let cat;
  try { cat = await authed(() => get("/mdprep/forcefields")); } catch { return { values: () => ({}), formats: [{ id: "gromacs", label: "GROMACS" }] }; }
  const selects = {};
  const paired = el("output", { class: "mono", id: "ff-paired" });
  for (const [key, label] of FIELDS) {
    const sel = el("select", { id: `ff-${key}` }, cat[key].map((o) => el("option", { value: o.id, text: key === "water" ? `${o.label} (${o.sites}-site)` : o.label })));
    sel.value = cat.default[key];
    sel.addEventListener("change", update);
    selects[key] = sel;
    host.append(el("label", { for: `ff-${key}`, text: label }), sel);
  }
  host.append(el("label", { for: "ff-paired", text: "Developed with water" }), paired);
  function update() {
    const p = cat.protein.find((x) => x.id === selects.protein.value);
    paired.textContent = p.developed_with.includes(selects.water.value) ? "yes" : "no";
    paired.dataset.level = paired.textContent === "yes" ? "ok" : "warn";
  }
  update();
  return { formats: cat.formats, values: () => Object.fromEntries(FIELDS.map(([key, , field]) => [field, selects[key].value])) };
}
