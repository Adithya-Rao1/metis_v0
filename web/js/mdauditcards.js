// Fault cards for the structure audit: code label, metric rows, residue and name chips and one decision control per fault.
import { el } from "./chrome.js";

export const SEVERITIES = [["blocker", "Blockers"], ["warning", "Warnings"], ["info", "Info"]];
const LABELS = {
  chain_gap: "Chain gap", terminus_truncated: "Truncated terminus", missing_atoms: "Missing atoms", altloc: "Alternate locations",
  partial_occupancy: "Partial occupancy", zero_occupancy: "Zero occupancy", nonstandard_residue: "Nonstandard residue", unmodeled_hetero: "Unmodeled hetero",
  metal_site: "Metal site", steric_clash: "Steric clash", ambiguous_protonation: "Ambiguous protonation", disulfide_geometry: "Disulfide geometry",
  duplicate_residue_id: "Duplicate residue ID", insertion_code: "Insertion codes", unknown_element: "Unknown element", ligand_name_mismatch: "Ligand name mismatch",
  ligand_missing_params: "Missing parameters", ligand_high_penalty: "High penalty", ligand_charge_noninteger: "Non-integer charge",
  ligand_hydrogens_missing: "Missing hydrogens", ligand_bond_order_ambiguous: "Ambiguous bond order", unclassified: "Unclassified",
};
const METRIC_LABELS = { pka: "pKa", ph: "pH", dist_to_ligand_a: "Ligand distance" };
const SCOPES = { protein: "Protein", ligand: "Ligand", system: "System" };
const sentence = (s) => s.charAt(0).toUpperCase() + s.slice(1);

export const faultLabel = (code) => LABELS[code] || sentence(code.replace(/_/g, " "));
export const optionLabel = (opt) => sentence(opt.replace(/_/g, " "));

export function runs(numbers) {
  const out = [];
  for (const n of [...numbers].sort((a, b) => a - b)) {
    const last = out[out.length - 1];
    if (last && n === last[1] + 1) last[1] = n; else if (!last || n !== last[1]) out.push([n, n]);
  }
  return out.map(([a, b]) => (a === b ? String(a) : `${a}-${b}`));
}

function metricRow(key, value) {
  const unit = key.endsWith("_a") ? " Å" : "";
  const name = METRIC_LABELS[key] || sentence(key.replace(/_a$/, "").replace(/^n_/, "").replace(/_/g, " "));
  const shown = typeof value === "number" && !Number.isInteger(value) ? String(Number(value.toFixed(2))) : String(value);
  return el("div", { class: "au-m" }, el("dt", { text: name }), el("dd", { class: "mono", text: shown + unit }));
}

function decisionControl(fault, chosen, label, onDecide) {
  return el("div", { class: "au-seg", role: "radiogroup", "aria-label": `Decision, ${label}` }, fault.options.map((opt) =>
    el("label", { class: "au-opt", "data-option": opt },
      el("input", { type: "radio", name: `au-${fault.id}`, value: opt, checked: chosen === opt, onchange: () => onDecide(fault.id, opt) }),
      el("span", { text: optionLabel(opt) }))));
}

function chips(fault) {
  const items = fault.residues.length ? runs(fault.residues).map((r) => `${fault.chain || ""} ${r}`.trim()) : fault.atoms;
  return el("ul", { class: "au-chips", "aria-label": "Location" },
    items.map((t) => el("li", { class: "chip mono", text: t })),
    (fault.names || []).map((t) => el("li", { class: "chip mono", "data-kind": "name", text: t })));
}

// `h`: { onDecide(id, option), onSelect(id), onLocate(fault) or null }
export function faultCard(fault, chosen, h) {
  const label = faultLabel(fault.code);
  const needs = fault.severity !== "info";
  const locatable = h.onLocate && fault.chain && fault.residues.length;
  return el("article", {
    class: "au-card", "aria-label": label, "data-fault": fault.id, "data-severity": fault.severity, "data-decided": String(!!chosen),
    onclick: () => h.onSelect(fault.id), onfocusin: () => h.onSelect(fault.id),
  },
  el("header", { class: "au-card-head" },
    el("h4", { text: label }), el("span", { class: "chip", text: SCOPES[fault.scope] }),
    needs && !chosen ? el("span", { class: "tag", "data-kind": "error", text: "Unreviewed" }) : null,
    locatable ? el("button", { class: "btn small", type: "button", text: "Locate", "aria-label": `Locate ${label}`, onclick: () => h.onLocate(fault) }) : null),
  el("dl", { class: "au-metrics" }, Object.entries(fault.metrics).map(([k, v]) => metricRow(k, v))),
  chips(fault),
  fault.options.length ? decisionControl(fault, chosen, label, h.onDecide) : null);
}

export function faultGroups(faults, decisionOf, h) {
  return SEVERITIES.flatMap(([sev, title]) => {
    const rows = faults.filter((f) => f.severity === sev);
    if (!rows.length) return [];
    return [el("section", { class: "au-group", "data-severity": sev, "aria-label": title },
      el("h3", {}, title, " ", el("span", { class: "mono", text: String(rows.length) })),
      el("div", { class: "au-cards" }, rows.map((f) => faultCard(f, decisionOf(f), h))))];
  });
}
