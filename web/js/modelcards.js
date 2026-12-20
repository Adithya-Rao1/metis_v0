// Model cards shared by the models page and the Add compounds page. Everything shown comes from GET /models; text goes in as text only.
import { el } from "./chrome.js";
import { describeEndpoint } from "./endpoints.js";

export const fmt = (v) => (typeof v === "number" ? (Number.isInteger(v) ? String(v) : v.toPrecision(4)) : typeof v === "boolean" ? (v ? "yes" : "no") : v == null ? "n/a" : String(v));
const isRecord = (v) => v && typeof v === "object" && !Array.isArray(v);

// An array of objects (reliability bins, coverage by similarity bin) becomes a small table: one row per element, one column per key.
export function miniTable(path, rows) {
  const keys = [...new Set(rows.flatMap((r) => (isRecord(r) ? Object.keys(r) : [])))];
  return el("table", { class: "subtable" }, el("caption", { class: "legend", text: `${path.replace(/_/g, " ")} (${rows.length} rows)` }),
    el("thead", {}, el("tr", {}, keys.map((k) => el("th", { scope: "col", text: k.replace(/_/g, " ") })))),
    el("tbody", {}, rows.map((r) => el("tr", {}, keys.map((k) => el("td", { class: "mono", text: r[k] != null && typeof r[k] === "object" ? JSON.stringify(r[k]) : fmt(r[k]) }))))));
}

// Flatten nested JSON (benchmark metrics) into [path, value] rows, preserving every key.
export function flatten(obj, prefix = "") {
  const out = [];
  for (const [k, v] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${k}` : k;
    if (isRecord(v)) out.push(...flatten(v, path));
    else if (Array.isArray(v) && v.length && v.every(isRecord)) out.push([path, miniTable(path, v)]);
    else out.push([path, Array.isArray(v) ? v.map((x) => (isRecord(x) ? JSON.stringify(x) : fmt(x))).join(", ") : fmt(v)]);
  }
  return out;
}

export const tbl = (cap, heads, rows, id) => el("div", { class: "tablewrap" }, el("table", { id }, el("caption", { text: cap }),
  el("thead", {}, el("tr", {}, heads.map((x) => el("th", { scope: "col", text: x })))),
  el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c) => (c && c.nodeType ? el("td", {}, c) : el("td", { class: "mono", text: String(c) }))))))));

export function coverageRows(m) {
  const ns = Object.keys(m.coverage_by_n).sort((a, b) => Number(a) - Number(b));
  return ns.map((n) => [n, fmt(m.coverage_by_n[n]), m.median_calibration_width_by_n?.[n] != null ? fmt(m.median_calibration_width_by_n[n]) : "n/a", m.runtime_by_n_seconds[n] != null ? fmt(m.runtime_by_n_seconds[n]) : "n/a"]);
}

// The metrics behind a card: benchmark against the baseline, then coverage and runtime per ensemble size.
function metricsPanel(m) {
  const rows = flatten(m.benchmark);
  return el("div", { class: "mcard-metrics-body" },
    rows.length ? tbl(`Held-out ${m.split_type} split`, ["Metric", "Value"], rows) : el("p", { class: "legend", text: "No benchmark metrics were recorded." }),
    tbl("Interval coverage and runtime", ["Ensemble size N", "Held-out coverage", "Median calibration width", "Runtime (s)"], coverageRows(m)),
    el("p", { class: "legend" }, el("a", { href: `model.html?e=${encodeURIComponent(m.endpoint)}`, text: "Datasets, licences and limitations" })));
}

// One card per model. With `select`, the card is a checkbox (id ep-<endpoint>) the user ticks to include the property; otherwise it
// carries `actions` (links). "Expand metrics" opens the full numbers in place so the card stays short.
export function modelCard(m, { select = null, actions = [] } = {}) {
  const d = describeEndpoint(m);
  const body = [
    el("span", { class: "mcard-title", text: d.title }),
    el("span", { class: "chip", text: `${m.endpoint} | ${m.kind}${m.units ? " | " + m.units : ""}` }),
    el("span", { class: "mcard-blurb", text: d.blurb }),
    d.use ? el("span", { class: "mcard-use" }, el("b", { text: "Use it for: " }), d.use) : null];
  const mid = `mx-${m.endpoint}`;
  const panel = el("div", { class: "mcard-metrics", id: mid, hidden: true }, metricsPanel(m));
  const toggle = el("button", { class: "btn small", type: "button", "aria-expanded": "false", "aria-controls": mid, text: "Expand metrics",
    onclick: () => { const open = panel.hidden; panel.hidden = !open; toggle.setAttribute("aria-expanded", String(open)); toggle.textContent = open ? "Hide metrics" : "Expand metrics"; } });
  const card = el("div", { class: "mcard", "data-endpoint": m.endpoint });
  if (select) {
    const box = el("input", { id: `ep-${m.endpoint}`, type: "checkbox", "data-endpoint": m.endpoint, checked: select.checked !== false,
      onchange: () => { card.dataset.selected = String(box.checked); select.onchange?.(box.checked); } });
    card.dataset.selected = String(box.checked);
    card.append(el("label", { class: "mcard-pick", for: box.id }, box, el("span", { class: "mcard-body" }, body)));
  } else {
    card.append(el("div", { class: "mcard-pick" }, el("span", { class: "mcard-body" }, body)));
  }
  card.append(el("div", { class: "mcard-actions" }, toggle, actions), panel);
  return card;
}
