// Floating agent panel on every signed-in page: opens when an agent connects, then shows its calls and takes instructions.
import { el } from "./chrome.js";
import { authed, get, post } from "./api.js";

let dock = null, last = null, timer = null;
const rows = [];

function build() {
  const feed = el("ol", { class: "wb-list", "data-testid": "dock-feed" });
  const text = el("input", { id: "dock-text", maxlength: 2000, "aria-label": "Instruction for the agent", size: 28 });
  const send = el("button", { class: "btn primary", type: "button", text: "Send", onclick: async () => {
    const body = text.value.trim();
    if (!body) return;
    try { await authed(() => post("/agent/messages", { body })); text.value = ""; } catch { /* the panel stays usable */ }
  } });
  const close = el("button", { class: "btn small", type: "button", text: "Close", onclick: () => { dock.hidden = true; } });
  dock = el("aside", { class: "agent-dock", "aria-label": "Agent", "data-testid": "agent-dock", hidden: true },
    el("div", { class: "inline" }, el("b", { text: "Agent connected" }), el("a", { href: "agent.html", text: "Open" }), close),
    feed, el("div", { class: "inline" }, text, send));
  document.body.append(dock);
  dock.feed = feed;
}

function add(e) {
  rows.unshift(e);
  rows.length = Math.min(rows.length, 6);
  dock.feed.replaceChildren(...rows.map((r) => el("li", { class: "wb-row mono", text: `${r.at.slice(11, 19)} ${r.tool || r.route}` })));
}

async function poll() {
  if (document.hidden) return;
  try {
    const r = await authed(() => get(`/agent/activity?after=${last ?? 0}`));
    if (last === null) { last = r.latest; return; }
    for (const e of r.events) {
      last = Math.max(last, e.id);
      if (e.tool === "initialize") dock.hidden = false;
      if (!dock.hidden) add(e);
    }
  } catch { /* offline or signed out: try again next tick */ }
}

export function mountAgentDock() {
  if (dock) return;
  build();
  poll();
  timer = setInterval(poll, 3000);
  return () => clearInterval(timer);
}
