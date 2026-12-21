// Pure logic for the Pareto explorer: CSV parsing and matching, request building, front classes, axis scaling, keyboard moves.
export const NAME_RE = /^[^\x00-\x1f\x7f]{1,64}$/;
export const MAX_OBJECTIVES = 10;

export function parseCsv(text) {
  const src = String(text).replace(/^﻿/, "");
  const first = src.split(/\r?\n/, 1)[0];
  const delim = [",", "\t", ";"].map((d) => [d, first.split(d).length]).sort((a, b) => b[1] - a[1])[0][0];
  const rows = [];
  let row = [], cell = "", quoted = false;
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (quoted) {
      if (ch === '"' && src[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === delim) { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && src[i + 1] === "\n") i++;
      row.push(cell); cell = "";
      if (row.some((c) => c.trim() !== "")) rows.push(row.map((c) => c.trim()));
      row = [];
    } else cell += ch;
  }
  row.push(cell);
  if (row.some((c) => c.trim() !== "")) rows.push(row.map((c) => c.trim()));
  return rows;
}

const numOrNull = (s) => {
  if (s == null || String(s).trim() === "") return null;
  const v = Number(s);
  return Number.isFinite(v) ? v : NaN;
};

// -> { props: [{name, values: {compoundId: {value, low, high}}}], unmatchedRows: [key], unmatchedCompounds: [id], problems: [text] }
export function matchCustom(rows, compounds) {
  const out = { props: [], unmatchedRows: [], unmatchedCompounds: [], problems: [] };
  if (rows.length < 2) { out.problems.push("The file needs a header row and at least one data row."); return out; }
  const [header, ...body] = rows;
  const lower = header.map((h) => h.toLowerCase());
  const cols = [];
  header.forEach((h, i) => {
    if (i === 0 || !h) return;
    const m = /^(.*)_(low|high)$/i.exec(h);
    if (m && header.some((x, j) => j !== i && x.toLowerCase() === m[1].toLowerCase())) return;
    cols.push({ name: h, i, lo: lower.indexOf(`${h.toLowerCase()}_low`), hi: lower.indexOf(`${h.toLowerCase()}_high`) });
  });
  if (!cols.length) { out.problems.push("No property columns found after the first column."); return out; }
  const byLabel = new Map(), bySmiles = new Map();
  for (const c of compounds) {
    if (c.label) byLabel.set(c.label.trim().toLowerCase(), c);
    for (const s of [c.canonical_smiles, c.smiles]) if (s) bySmiles.set(s, c);
  }
  const seen = new Set();
  const found = cols.map((c) => ({ name: c.name, values: {} }));
  body.forEach((r, ri) => {
    const key = r[0] || "";
    const c = byLabel.get(key.toLowerCase()) || bySmiles.get(key);
    if (!c) { out.unmatchedRows.push(key || `row ${ri + 2}`); return; }
    seen.add(c.id);
    cols.forEach((col, k) => {
      const value = numOrNull(r[col.i]);
      if (value == null) return;
      const low = col.lo >= 0 ? numOrNull(r[col.lo]) : null, high = col.hi >= 0 ? numOrNull(r[col.hi]) : null;
      if ([value, low, high].some(Number.isNaN)) { out.problems.push(`Row ${ri + 2}, column ${col.name}: not a number.`); return; }
      found[k].values[c.id] = { value, low, high };
    });
  });
  out.props = found.filter((p) => Object.keys(p.values).length);
  for (const p of found) if (!out.props.includes(p)) out.problems.push(`Column ${p.name} has no numeric values for matched compounds.`);
  out.unmatchedCompounds = compounds.filter((c) => !seen.has(c.id)).map((c) => c.id);
  return out;
}

// objs: [{name, source, endpoint?, values?, higher, window: [lo, hi] | null}] -> POST body
export function buildRequest(objs) {
  return { objectives: objs.map((o) => ({
    name: o.name, source: o.source, higher_is_better: !!o.higher,
    ...(o.source === "model" ? { endpoint: o.endpoint } : { values: o.values }),
    ...(o.window ? { window: o.window } : {}),
  })) };
}

export function validateObjectives(objs) {
  if (objs.length < 2) return "Pick at least two objectives.";
  if (objs.length > MAX_OBJECTIVES) return `Use at most ${MAX_OBJECTIVES} objectives.`;
  const seen = new Set();
  for (const o of objs) {
    if (!NAME_RE.test(o.name)) return `Property name "${o.name}" must contain 1 to 64 printable characters.`;
    if (seen.has(o.name)) return `Name "${o.name}" is used twice.`;
    seen.add(o.name);
    if (o.window && !(o.window[0] < o.window[1])) return `Window for ${o.name}: the low end must be below the high end.`;
  }
  return null;
}

export const frontClass = (c) => (c.on_point_front && c.on_interval_front ? "both" : c.on_point_front ? "point" : c.on_interval_front ? "interval" : "dominated");
export const onFront = (c, mode) => (mode === "interval" ? c.on_interval_front : c.on_point_front);
export const dominators = (c, mode) => (mode === "interval" ? c.dominated_by_interval : c.dominated_by_point);
export const CLASS_TEXT = { both: "Non-dominated (both criteria)", point: "Non-dominated (point criterion)", interval: "Non-dominated (interval criterion)", dominated: "Dominated" };

// -> { scored: [{c, x, y}], unscored: [{c, missing: [name]}] }
export function plotPoints(compounds, xName, yName) {
  const scored = [], unscored = [];
  for (const c of compounds) {
    const x = c.values?.[xName]?.value, y = c.values?.[yName]?.value;
    if (Number.isFinite(x) && Number.isFinite(y)) scored.push({ c, x, y });
    else unscored.push({ c, missing: [xName, yName].filter((n) => !Number.isFinite(c.values?.[n]?.value)) });
  }
  return { scored, unscored };
}

export function niceTicks(lo, hi, n = 5) {
  if (!(hi > lo)) return [lo];
  const raw = (hi - lo) / n, p = 10 ** Math.floor(Math.log10(raw)), f = raw / p;
  const step = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p;
  const out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi + step * 1e-9; t += step) out.push(Number(t.toFixed(10)));
  return out;
}

// Domain over values (and intervals when withBars) with 6% padding; a flat axis gets a unit span.
export function axisDomain(items, pick, withBars = false) {
  let lo = Infinity, hi = -Infinity;
  for (const it of items) {
    const v = pick(it);
    if (!v) continue;
    for (const x of withBars ? [v.value, v.low, v.high] : [v.value]) if (Number.isFinite(x)) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
  }
  if (!Number.isFinite(lo)) return [0, 1];
  if (hi === lo) return [lo - 0.5, hi + 0.5];
  const pad = (hi - lo) * 0.06;
  return [lo - pad, hi + pad];
}

export const scaleLinear = ([d0, d1], [r0, r1]) => (v) => r0 + ((v - d0) / (d1 - d0)) * (r1 - r0);

// Nearest point in the arrow's direction (screen coordinates); the index of `from` when none lies that way.
export function neighbor(pts, from, dir) {
  const a = pts[from];
  let best = from, bestScore = Infinity;
  pts.forEach((p, i) => {
    if (i === from) return;
    const dx = p.px - a.px, dy = p.py - a.py;
    const along = dir === "right" ? dx : dir === "left" ? -dx : dir === "down" ? dy : -dy;
    const across = dir === "left" || dir === "right" ? Math.abs(dy) : Math.abs(dx);
    if (along <= 0) return;
    const score = along + 2 * across;
    if (score < bestScore) { bestScore = score; best = i; }
  });
  return best;
}

export const fmtNum = (v) => (v == null || !Number.isFinite(v) ? "" : Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2));
export const fmtValue = (v) => (!v ? "" : v.low != null && v.high != null ? `${fmtNum(v.value)} [${fmtNum(v.low)}, ${fmtNum(v.high)}]` : fmtNum(v.value));

export function tableRows(result, names, { mode, frontOnly, query, sortKey, sortDir }) {
  const q = query.trim().toLowerCase();
  const rows = result.compounds.filter((c) => (!frontOnly || onFront(c, mode)) && (!q || (c.label || c.smiles).toLowerCase().includes(q) || c.smiles.toLowerCase().includes(q)));
  const keyOf = (c) => (sortKey === "label" ? (c.label || c.smiles).toLowerCase() : sortKey === "dominators" ? dominators(c, mode) : sortKey === "front" ? Number(onFront(c, mode)) : c.values?.[sortKey]?.value);
  rows.sort((a, b) => {
    const x = keyOf(a), y = keyOf(b);
    if (x == null && y == null) return 0;
    if (x == null) return 1;
    if (y == null) return -1;
    return (x < y ? -1 : x > y ? 1 : 0) * (sortDir === "desc" ? -1 : 1);
  });
  return rows;
}

const csvCell = (s) => (/[",\n\r]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s);
const safeText = (s) => (/^[=+@\t]/.test(s) ? `'${s}` : s);
export function tableCsv(rows, names, mode) {
  const head = ["label", "smiles", ...names.flatMap((n) => [n, `${n}_low`, `${n}_high`]), "on_point_front", "on_interval_front", `dominated_by_${mode}`];
  const lines = rows.map((c) => [safeText(c.label || ""), safeText(c.smiles),
    ...names.flatMap((n) => { const v = c.values?.[n]; return [v?.value ?? "", v?.low ?? "", v?.high ?? ""]; }),
    c.on_point_front, c.on_interval_front, dominators(c, mode)].map((x) => csvCell(String(x))).join(","));
  return [head.map(csvCell).join(","), ...lines].join("\n") + "\n";
}
