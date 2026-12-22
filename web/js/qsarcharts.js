// SVG charts for a finished QSAR job (parity scatter, model comparison), built with the same idiom as the Pareto plot.
import { el, svg } from "./chrome.js";
import { fmtNum, neighbor, niceTicks, scaleLinear } from "./paretolib.js";

export const fixed = (v, d = 2) => (v == null || !Number.isFinite(Number(v)) ? "n/a" : Number(v).toFixed(d));
const DOMAIN_TEXT = { in: "In domain", out: "Outside domain", na: "n/a" };
const domainOf = (p) => (p.in_domain === true ? "in" : p.in_domain === false ? "out" : "na");

function tooltip() {
  const tip = el("div", { class: "qr-tip", role: "tooltip", hidden: true });
  return {
    tip,
    show(title, rows, [fx, fy]) {
      tip.replaceChildren(el("b", { text: title }), ...rows.map(([k, v]) => el("div", { text: `${k}: ${v}` })));
      tip.hidden = false;
      tip.style.left = `${Math.min(fx * 100, 62)}%`;
      tip.style.top = `${Math.min(fy * 100 + 3, 70)}%`;
    },
    hide() { tip.hidden = true; },
  };
}

function axes(sx, sy, ticksX, ticksY, M, W, H, labels) {
  const kids = [];
  for (const t of ticksX) kids.push(svg("line", { class: "qr-grid", x1: sx(t), x2: sx(t), y1: M.t, y2: H - M.b }), svg("text", { x: sx(t), y: H - M.b + 14, "text-anchor": "middle", text: fmtNum(t) }));
  for (const t of ticksY) kids.push(svg("line", { class: "qr-grid", x1: M.l, x2: W - M.r, y1: sy(t), y2: sy(t) }), svg("text", { x: M.l - 6, y: sy(t) + 4, "text-anchor": "end", text: fmtNum(t) }));
  const cy = (M.t + H - M.b) / 2;
  kids.push(svg("line", { class: "qr-axis", x1: M.l, x2: W - M.r, y1: H - M.b, y2: H - M.b }), svg("line", { class: "qr-axis", x1: M.l, x2: M.l, y1: M.t, y2: H - M.b }),
    svg("text", { x: (M.l + W - M.r) / 2, y: H - 6, "text-anchor": "middle", text: labels[0] }),
    svg("text", { x: 12, y: cy, "text-anchor": "middle", transform: `rotate(-90 12 ${cy})`, text: labels[1] }));
  return kids;
}

const swatch = (cls, text) => el("li", {}, el("span", { class: `qr-sw ${cls}` }), text);

// ---------------------------------------------------------------- parity
const P = { W: 520, H: 440, M: { l: 52, r: 16, t: 14, b: 42 } };

function parityDomain(points) {
  const vals = points.flatMap((p) => [p.y, p.pred, p.lo, p.hi]).filter(Number.isFinite);
  const lo = Math.min(...vals), hi = Math.max(...vals), pad = (hi - lo || 1) * 0.06;
  return [lo - pad, hi + pad];
}

function pointRows(p) {
  const rows = [["Measured", fixed(p.y)], ["Predicted", fixed(p.pred)]];
  if (p.lo != null && p.hi != null) rows.push(["Interval", `${fixed(p.lo)} to ${fixed(p.hi)}`]);
  if (p.similarity != null) rows.push(["Similarity", fixed(p.similarity)]);
  rows.push(["Domain", DOMAIN_TEXT[domainOf(p)]]);
  return rows;
}

export function parityPanel(points) {
  const { W, H, M } = P, dom = parityDomain(points);
  const sx = scaleLinear(dom, [M.l, W - M.r]), sy = scaleLinear(dom, [H - M.b, M.t]);
  const ticks = niceTicks(dom[0], dom[1]);
  const hasDomain = points.some((p) => p.in_domain != null), hasBars = points.some((p) => p.lo != null && p.hi != null);
  const S = { mode: "all", active: 0 };
  const plot = svg("svg", { class: "qr-svg", viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": "Parity plot, test set. Arrow keys move between points.", "data-testid": "qr-parity" });
  const tip = tooltip(), count = el("span", { class: "mono", role: "status", "aria-live": "polite", "data-testid": "qr-count" });
  let pts = [];

  const visible = () => points.filter((p) => S.mode === "all" || domainOf(p) === S.mode);
  function draw(focusIndex = null) {
    const shown = visible();
    pts = shown.map((p) => ({ p, px: sx(p.y), py: sy(p.pred) }));
    if (S.active >= pts.length) S.active = 0;
    const kids = axes(sx, sy, ticks, ticks, M, W, H, ["Measured", "Predicted"]);
    kids.push(svg("line", { class: "qr-diag", x1: sx(dom[0]), y1: sy(dom[0]), x2: sx(dom[1]), y2: sy(dom[1]) }));
    for (const { p, px } of pts) if (p.lo != null && p.hi != null) kids.push(svg("line", { class: "qr-bar", x1: px, x2: px, y1: sy(p.hi), y2: sy(p.lo) }));
    pts.forEach(({ p, px, py }, i) => {
      const where = () => tip.show(p.smiles, pointRows(p), [px / W, py / H]);
      kids.push(svg("circle", {
        class: `qr-pt ${domainOf(p)}`, cx: px, cy: py, r: 5, role: "button", tabindex: i === S.active ? 0 : -1, "data-domain": domainOf(p),
        "aria-label": `${p.smiles.slice(0, 80)}, measured ${fixed(p.y)}, predicted ${fixed(p.pred)}, ${DOMAIN_TEXT[domainOf(p)]}`,
        onmouseenter: where, onmouseleave: tip.hide, onclick: where, onblur: tip.hide, onfocus: () => { S.active = i; where(); },
      }));
    });
    plot.replaceChildren(...kids);
    count.textContent = `n = ${shown.length}/${points.length}`;
    if (!pts.length) plot.append(svg("text", { x: W / 2, y: H / 2, "text-anchor": "middle", text: "No points" }));
    if (focusIndex != null) plot.querySelectorAll(".qr-pt")[focusIndex]?.focus();
  }

  plot.addEventListener("keydown", (ev) => {
    const dir = { ArrowRight: "right", ArrowLeft: "left", ArrowUp: "up", ArrowDown: "down" }[ev.key];
    if (ev.key === "Escape") tip.hide();
    if (!dir || !pts.length) return;
    ev.preventDefault();
    S.active = neighbor(pts, S.active, dir);
    plot.querySelectorAll(".qr-pt").forEach((n, k) => n.setAttribute("tabindex", k === S.active ? "0" : "-1"));
    plot.querySelectorAll(".qr-pt")[S.active].focus();
  });

  const filter = hasDomain ? el("label", { class: "inline", for: "qr-domain" }, "Domain ",
    el("select", { id: "qr-domain", onchange: (ev) => { S.mode = ev.target.value; tip.hide(); draw(); } },
      ...[["all", "All"], ["in", "In domain"], ["out", "Outside domain"]].map(([v, t]) => el("option", { value: v, text: t })))) : null;
  const key = el("ul", { class: "qr-key", "aria-label": "Legend" }, hasDomain ? [swatch("in", "In domain"), swatch("out", "Outside domain")] : swatch("na", "Test compound"),
    swatch("diag", "y = x"), hasBars ? swatch("bar", "Prediction interval") : null);
  draw();
  return el("div", { class: "qr-panel", id: "qr-parity-panel" }, el("div", { class: "qr-tools" }, filter, count),
    el("div", { class: "qr-plotwrap" }, plot, tip.tip), key);
}

// ---------------------------------------------------------------- model comparison
const ROW = 30, MM = { l: 78, r: 112, t: 30, b: 34 }, MW = 520;

export function modelsPanel(models) {
  const H = MM.t + models.length * ROW + MM.b;
  const xmax = Math.max(...models.flatMap((m) => [m.cv_rmse, m.test_rmse]).filter(Number.isFinite), 0.01) * 1.08;
  const sx = scaleLinear([0, xmax], [MM.l, MW - MM.r]);
  const tip = tooltip();
  const kids = [];
  for (const t of niceTicks(0, xmax)) kids.push(svg("line", { class: "qr-grid", x1: sx(t), x2: sx(t), y1: MM.t - 6, y2: H - MM.b }), svg("text", { x: sx(t), y: H - MM.b + 14, "text-anchor": "middle", text: fmtNum(t) }));
  kids.push(svg("line", { class: "qr-axis", x1: MM.l, x2: MM.l, y1: MM.t - 6, y2: H - MM.b }), svg("text", { x: (MM.l + MW - MM.r) / 2, y: H - 6, "text-anchor": "middle", text: "RMSE" }),
    svg("text", { class: "qr-colhead", x: MW - 70, y: MM.t - 12, "text-anchor": "end", text: "CV" }), svg("text", { class: "qr-colhead", x: MW - 14, y: MM.t - 12, "text-anchor": "end", text: "Test" }));
  models.forEach((m, i) => {
    const cy = MM.t + i * ROW + ROW / 2, rows = [["CV RMSE", fixed(m.cv_rmse)], ["Test RMSE", fixed(m.test_rmse)], ["Selected", m.selected ? "yes" : "no"]];
    const show = () => tip.show(m.name, rows, [sx(m.cv_rmse ?? 0) / MW, cy / H]);
    kids.push(svg("g", {
      class: `qr-row${m.selected ? " sel" : ""}`, role: "img", tabindex: 0, "data-model": m.name, "data-selected": String(m.selected),
      "aria-label": `${m.name}, CV RMSE ${fixed(m.cv_rmse)}, test RMSE ${fixed(m.test_rmse)}${m.selected ? ", selected" : ""}`,
      onmouseenter: show, onmouseleave: tip.hide, onfocus: show, onblur: tip.hide,
    },
    svg("rect", { class: "qr-rowbg", x: 0, y: cy - ROW / 2, width: MW, height: ROW }),
    svg("text", { class: "qr-name", x: MM.l - 8, y: cy + 4, "text-anchor": "end", text: m.name }),
    m.cv_rmse != null ? svg("rect", { class: "qr-cv", x: MM.l, y: cy - 7, width: Math.max(0, sx(m.cv_rmse) - MM.l), height: 14 }) : null,
    m.test_rmse != null ? svg("circle", { class: "qr-test", cx: sx(m.test_rmse), cy, r: 5 }) : null,
    svg("text", { class: "qr-val", x: MW - 70, y: cy + 4, "text-anchor": "end", text: fixed(m.cv_rmse) }),
    svg("text", { class: "qr-val", x: MW - 14, y: cy + 4, "text-anchor": "end", text: fixed(m.test_rmse) })));
  });
  const plot = svg("svg", { class: "qr-svg", viewBox: `0 0 ${MW} ${H}`, role: "group", "aria-label": "Model comparison by RMSE", "data-testid": "qr-models" }, kids);
  plot.addEventListener("keydown", (ev) => { if (ev.key === "Escape") tip.hide(); });
  return el("div", { class: "qr-panel", id: "qr-models-panel" }, el("div", { class: "qr-plotwrap" }, plot, tip.tip),
    el("ul", { class: "qr-key", "aria-label": "Legend" }, swatch("cv", "Grouped CV RMSE"), swatch("test", "Test RMSE"), swatch("selbar", "Selected")));
}
