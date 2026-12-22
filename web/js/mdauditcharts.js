// Residue strips for the structure audit: one SVG cell per residue slot, colored by state, with a state count key.
import { el, svg } from "./chrome.js";

export const STATE_LABEL = { ok: "Resolved", missing: "Missing", altloc: "Altloc", partial_occupancy: "Partial occupancy", nonstandard: "Nonstandard", clash: "Clash" };
const PITCH = 12, CELL = 10, PAD = 3, TOP = 16, CELL_H = 16, MARK_Y = TOP + CELL_H + 3, HEIGHT = MARK_Y + 5;

function tooltip(host) {
  const tip = el("div", { class: "au-tip", role: "tooltip", hidden: true });
  return {
    tip,
    show(cell, title, state) {
      tip.replaceChildren(el("b", { text: title }), el("div", { text: state }));
      tip.hidden = false;
      const at = cell.getBoundingClientRect(), box = host.getBoundingClientRect();
      tip.style.left = `${Math.max(0, Math.min(at.left - box.left, box.width - 130))}px`;
    },
    hide() { tip.hidden = true; },
  };
}

function axis(strip) {
  const kids = [];
  strip.cells.forEach((c, i) => {
    if (c.number % 10 !== 0) return;
    const x = PAD + i * PITCH + CELL / 2;
    kids.push(svg("line", { class: "au-tick", x1: x, x2: x, y1: TOP - 4, y2: TOP - 1 }), svg("text", { x, y: 9, "text-anchor": "middle", text: c.number }));
  });
  return kids;
}

// `ligand`: residue numbers that sit near the ligand; `onPick(number)` runs on click, Enter and Space.
export function sequenceStrip(strip, { ligand = new Set(), onPick }) {
  const width = PAD * 2 + strip.cells.length * PITCH;
  const plot = el("div", { class: "au-plot" });
  const tip = tooltip(plot);
  const rects = strip.cells.map((c, i) => {
    const label = `${c.name} ${c.number}`;
    const show = (ev) => tip.show(ev.currentTarget, label, STATE_LABEL[c.state]);
    return svg("rect", {
      class: `au-c ${c.state}`, x: PAD + i * PITCH, y: TOP, width: CELL, height: CELL_H, rx: 1.5, role: "button", tabindex: i === 0 ? 0 : -1,
      "data-n": c.number, "data-state": c.state, "aria-label": `${label}, ${STATE_LABEL[c.state]}`,
      onmouseenter: show, onmouseleave: tip.hide, onfocus: show, onblur: tip.hide, onclick: () => onPick(c.number),
    });
  });
  const marks = strip.cells.flatMap((c, i) => (ligand.has(c.number) ? [svg("rect", { class: "au-lig", "data-n": c.number, x: PAD + i * PITCH, y: MARK_Y, width: CELL, height: 3 })] : []));
  const plotSvg = svg("svg", { class: "au-svg", width, height: HEIGHT, viewBox: `0 0 ${width} ${HEIGHT}`, role: "group", "aria-label": `Chain ${strip.chain} residues. Arrow keys move between residues.` }, axis(strip), rects, marks);
  const step = { ArrowLeft: -1, ArrowRight: 1, PageUp: -10, PageDown: 10 };
  plotSvg.addEventListener("keydown", (ev) => {
    const at = rects.indexOf(document.activeElement);
    if (ev.key === "Escape") tip.hide();
    if (at < 0) return;
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onPick(strip.cells[at].number); return; }
    const next = ev.key === "Home" ? 0 : ev.key === "End" ? rects.length - 1 : at + (step[ev.key] || 0);
    if (!(ev.key in step) && ev.key !== "Home" && ev.key !== "End") return;
    ev.preventDefault();
    const to = Math.max(0, Math.min(rects.length - 1, next));
    rects.forEach((r, k) => r.setAttribute("tabindex", k === to ? "0" : "-1"));
    rects[to].focus();
  });
  plot.append(el("div", { class: "au-scroll" }, plotSvg), tip.tip);
  const node = el("div", { class: "au-strip", "data-chain": strip.chain },
    el("div", { class: "au-chain" }, el("b", { text: strip.chain }), el("span", { class: "mono", text: `${strip.first}-${strip.last}` })), plot);
  const byNumber = new Map(strip.cells.map((c, i) => [c.number, rects[i]]));
  return {
    node,
    setSelected(numbers) { for (const [n, r] of byNumber) r.classList.toggle("sel", numbers.has(n)); },
  };
}

export function stateKey(strips) {
  const counts = Object.fromEntries(Object.keys(STATE_LABEL).map((s) => [s, 0]));
  for (const s of strips) for (const c of s.cells) counts[c.state] += 1;
  return el("ul", { class: "au-key", "aria-label": "Residue states" }, Object.entries(STATE_LABEL).map(([s, label]) =>
    el("li", { "data-state": s }, svg("svg", { class: "au-sw", width: 12, height: 12, "aria-hidden": "true" }, svg("rect", { class: `au-c ${s}`, x: 1, y: 1, width: 10, height: 10, rx: 1.5 })),
      label, " ", el("b", { class: "mono", text: String(counts[s]) }))).concat(
    el("li", { "data-state": "ligand" }, svg("svg", { class: "au-sw", width: 12, height: 12, "aria-hidden": "true" }, svg("rect", { class: "au-lig", x: 1, y: 4, width: 10, height: 3 })), "Ligand contact")));
}
