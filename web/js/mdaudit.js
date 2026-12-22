// Structure audit panel: counts, residue strips and fault cards with an optional decision per fault. Never blocks preparation.
import { el, say, stateBox, svg } from "./chrome.js";
import { authed, describeError, get, post } from "./api.js";
import { SharedViewer } from "./viewer.js";
import { sequenceStrip, stateKey } from "./mdauditcharts.js";
import { SEVERITIES, faultGroups } from "./mdauditcards.js";

const DEBOUNCE_MS = 250;
const FOCUS_MS = 350;  // after the decision batch is sent, so a click burst is not slowed by WebGL redraws
const RANK = Object.fromEntries(SEVERITIES.map(([s], i) => [s, i]));

function tile(label, value, kind) {
  return el("div", { class: "au-tile" }, el("dt", { text: label }), el("dd", { class: "mono", "data-kind": kind, text: String(value) }));
}

function header(r, stale, onAckAll, canAck) {
  const needed = r.counts.blocker + r.counts.warning;
  return el("div", { class: "au-head" },
    el("span", { class: "tag au-decided", role: "status", text: `Decided ${needed - r.counts.undecided}/${needed}` }),
    stale ? el("span", { class: "tag au-stale", "data-kind": "note", text: "Stale" }) : null,
    el("dl", { class: "au-tiles" }, tile("Blockers", r.counts.blocker), tile("Warnings", r.counts.warning), tile("Info", r.counts.info),
      tile("Unreviewed", r.counts.undecided), tile("Checks", `${r.checks_run}/${r.checks_total}`, r.checks_run < r.checks_total ? "error" : null)),
    el("button", { class: "btn small au-ack-all", type: "button", text: "Acknowledge all warnings", disabled: !canAck, onclick: onAckAll }));
}

const MARK = { blocker: "#ee8470", warning: "#d6b658", info: "#6aa5e6" };

function legend() {
  return el("ul", { class: "au-key", "aria-label": "Structure colors" }, SEVERITIES.map(([s, label]) =>
    el("li", { "data-severity": s }, svg("svg", { class: "au-sw", width: 12, height: 12, "aria-hidden": "true" },
      svg("rect", { x: 1, y: 1, width: 10, height: 10, rx: 1.5, fill: MARK[s] })), label)));
}

// `view`: a column element that holds the 3D structure beside the audit, shown for the whole audit and following the selected fault.
export function initAudit(host, { locate = true, view: side = null } = {}) {
  const S = { id: null, report: null, stale: false, selected: null, sent: {}, pending: {}, timer: null, strips: null, stripKey: "", viewer: null, loaded: null };
  const msg = el("div", { class: "au-msg", role: "status", "aria-live": "polite" });
  const canvas = el("div", { class: "au-3d", role: "img", "aria-label": "3D view of the audited residues" });
  const view = el("div", { class: side ? "au-view au-side" : "au-view", hidden: true }, canvas, side ? legend() : null);
  side?.replaceChildren(view);
  const decisionOf = (f) => S.pending[f.id] ?? S.sent[f.id] ?? f.decision;

  function ligandResidues(chain) {
    const near = S.report.faults.filter((f) => f.chain === chain && f.metrics.dist_to_ligand_a != null);
    return new Set(near.flatMap((f) => f.residues));
  }
  function buildStrips() {
    const key = JSON.stringify(S.report.strips) + JSON.stringify(S.report.faults.map((f) => [f.chain, f.residues, f.metrics.dist_to_ligand_a]));
    if (key === S.stripKey) return;
    S.stripKey = key;
    S.strips = S.report.strips.map((s) => ({ chain: s.chain, ...sequenceStrip(s, { ligand: ligandResidues(s.chain), onPick: (n) => pick(s.chain, n) }) }));
  }
  function pick(chain, number) {
    const hits = S.report.faults.filter((f) => f.chain === chain && f.residues.includes(number)).sort((a, b) => RANK[a.severity] - RANK[b.severity]);
    if (hits.length) select(hits[0].id, true);
  }
  function select(id, scroll = false) {
    S.selected = id;
    const fault = S.report.faults.find((f) => f.id === id);
    for (const s of S.strips) s.setSelected(new Set(fault && fault.chain === s.chain ? fault.residues : []));
    for (const c of host.querySelectorAll(".au-card")) c.dataset.selected = String(c.dataset.fault === id);
    if (scroll) host.querySelector(`.au-card[data-selected="true"]`)?.scrollIntoView({ block: "nearest" });
    if (side && id !== S.focused && fault?.chain && fault.residues.length && S.viewer?.ok && S.loaded === S.id) {
      S.focused = id;
      clearTimeout(S.focusTimer);
      S.focusTimer = setTimeout(() => S.viewer.focusResidues(fault.chain, fault.residues), FOCUS_MS);
    }
  }

  function marks() {
    const rank = (s) => RANK[s];
    return [...S.report.faults].filter((f) => f.chain && f.residues.length).sort((a, b) => rank(b.severity) - rank(a.severity))
      .map((f) => ({ chain: f.chain, resi: f.residues, color: MARK[f.severity] }));
  }
  async function ensureView() {
    view.hidden = false;
    S.viewer ??= new SharedViewer(canvas);
    if (!S.viewer.ok || S.loaded === S.id) return;
    S.viewer.showDocking({ pdb: (await authed(() => get(`/mdprep/jobs/${S.id}/structure`))).text });
    S.viewer.markResidues(marks());
    S.loaded = S.id;
    S.focused = null;
  }

  async function showLocation(fault) {
    try {
      await ensureView();
      S.viewer.focusResidues(fault.chain, fault.residues);
    } catch (e) { say(msg, describeError(e).message, "error"); }
  }

  function take({ report, stale }) {
    S.report = report;
    S.stale = !!stale;
  }
  function decide(id, option) {
    S.pending[id] = option;
    clearTimeout(S.timer);
    S.timer = setTimeout(flush, DEBOUNCE_MS);
    render();
  }
  async function flush() {
    S.sent = { ...S.sent, ...S.pending };
    const decisions = S.pending;
    S.pending = {};
    try {
      take(await authed(() => post(`/mdprep/jobs/${S.id}/audit/decisions`, { decisions })));
      say(msg, "", "ok");
    } catch (e) { say(msg, describeError(e).message, "error"); }
    for (const id of Object.keys(decisions)) delete S.sent[id];
    render();
  }

  function render() {
    const r = S.report;
    buildStrips();
    const open = r.faults.filter((f) => f.severity === "warning" && !decisionOf(f));
    const handlers = { onDecide: decide, onSelect: (id) => id !== S.selected && select(id), onLocate: locate ? showLocation : null };
    const picked = host.contains(document.activeElement) ? document.activeElement.closest("[data-fault]")?.dataset.fault : null;
    host.replaceChildren(header(r, S.stale, () => open.forEach((f) => decide(f.id, "acknowledge")), open.length > 0),
      el("div", { class: "au-strips" }, S.strips.map((s) => s.node)), stateKey(r.strips), ...(side ? [] : [view]), ...faultGroups(r.faults, decisionOf, handlers), msg);
    select(S.selected);
    const card = picked && host.querySelector(`[data-fault="${CSS.escape(picked)}"]`);
    if (card) (card.querySelector("input:checked") ?? card.querySelector("input"))?.focus();
  }

  return {
    reset() { clearTimeout(S.timer); Object.assign(S, { id: null, report: null, stale: false, selected: null, sent: {}, pending: {}, stripKey: "", loaded: null }); clearTimeout(S.focusTimer); host.hidden = true; host.replaceChildren(); view.hidden = true; },
    jobId: () => (S.report ? S.id : null),
    async run(id, ph) {
      Object.assign(S, { id, selected: null, sent: {}, pending: {}, loaded: null });
      view.hidden = true;
      host.hidden = false;
      host.replaceChildren(stateBox("loading", "Auditing..."));
      try {
        take(await authed(() => post(`/mdprep/jobs/${id}/audit`, { ph })));
        render();
        if (side) await ensureView().catch((e) => say(msg, describeError(e).message, "error"));
      } catch (e) { host.replaceChildren(stateBox("error", describeError(e).message, { retry: () => this.run(id, ph) })); }
    },
  };
}
