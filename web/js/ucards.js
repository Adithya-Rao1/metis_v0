// Inline uncertainty cards for one compound: value and interval on the property range, the uncertainty split, nearest training compounds.
import { el, stateBox } from "./chrome.js";
import { authed, get } from "./api.js";
import { cellText } from "./format.js";

export function rangeBar(lo, hi, value, ilo, ihi, loText, hiText) {
  const span = hi - lo || 1, pct = (x) => Math.min(100, Math.max(0, ((x - lo) / span) * 100));
  const track = el("div", { class: "rbar", role: "img", "aria-label": "Predicted value and interval on the property range" });
  if (ilo != null && ihi != null) {
    const band = el("i", { class: "band" });
    band.style.left = `${pct(ilo).toFixed(2)}%`; band.style.width = `${(pct(ihi) - pct(ilo)).toFixed(2)}%`;
    track.append(band);
  }
  const dot = el("b", { class: "dot" }); dot.style.left = `${pct(value).toFixed(2)}%`;
  track.append(dot);
  return el("div", { class: "rwrap" }, track, el("div", { class: "rticks mono" }, el("span", { text: loText }), el("span", { text: hiText })));
}

const detailCache = new Map();
function loadDetail(id) {
  if (!detailCache.has(id)) detailCache.set(id, authed(() => get(`/predictions/${id}/uncertainty`)).catch(() => null));
  return detailCache.get(id);
}

// preds: [{ id, prediction }]; isCurrent() lets a newer selection cancel late fills.
export function fillUncertainty(host, { pid, cid, preds, cards, label, isCurrent = () => true }) {
  host.replaceChildren();
  for (const entry of preds) {
    const p = entry.prediction, e = p.endpoint, t = cellText(p), dr = cards[e]?.default_range ?? null;
    const card = el("article", { class: "ucard", "data-endpoint": e },
      el("header", {}, el("a", { href: `model.html?e=${encodeURIComponent(e)}`, text: label(e) }), el("span", { class: "chip", text: `N ${p.ensemble_n} | n ${p.sample_size}` })),
      el("div", { class: "uval" }, el("span", { class: "mono big", text: t.main }), el("span", { class: "legend", text: t.sub })));
    if (p.kind === "classification") card.append(rangeBar(0, 1, p.probability, null, null, "0", "1"));
    else if (dr) card.append(rangeBar(dr[0], dr[1], p.value, p.interval_low, p.interval_high, String(dr[0]), String(dr[1])));
    const slot = el("div", { class: "ushare" });
    card.append(slot, el("a", { class: "legend", href: `compound.html?p=${pid}&c=${cid}&e=${encodeURIComponent(e)}`, text: "Full uncertainty analysis" }));
    host.append(card);
    loadDetail(entry.id).then((d) => {
      if (!isCurrent() || !d) return;
      const b = d.prediction?.breakdown;
      if (b) {
        const parts = [["Model disagreement", b.ensemble_disagreement], ["Training set similarity", b.similarity_to_training], ["Assay noise", b.assay_noise]];
        slot.replaceChildren(...parts.map(([k, v], i) => {
          const fill = el("i", { class: `seg-${i}`, title: `${k} ${Math.round(v * 100)}%` }); fill.style.width = `${(v * 100).toFixed(2)}%`;
          return el("div", { class: "urow" }, el("span", { text: k }), el("span", { class: "bar" }, fill), el("span", { class: "mono", text: `${Math.round(v * 100)}%` }));
        }));
      }
      const nn = d.nearest_training || [];
      if (nn.length) slot.append(el("details", { class: "unear" }, el("summary", { text: `Nearest training compounds (${nn.length})` }),
        nn.slice(0, 5).map((n) => el("div", { class: "legend mono", text: `Tanimoto ${Number(n.similarity).toFixed(2)} | label ${n.label} | ${n.smiles}` }))));
    });
  }
  if (!host.children.length) host.append(stateBox("empty", "No predictions for this compound yet."));
}
