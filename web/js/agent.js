// Live agent activity (GET /agent/activity), instructions for the agent (POST /agent/messages) and Stop (revokes a token).
import { el, renderChrome, say } from "./chrome.js";
import { authed, del, describeError, get, post, requireSession } from "./api.js";

const $ = (id) => document.getElementById(id);
const user = await requireSession();
renderChrome({ current: "agent.html", crumb: "Agent", user });
$("ag-frame").hidden = false;

let last = 0, total = 0;
const seen = new Set();

function row(e) {
  return el("li", { class: "wb-row", "data-event": e.id },
    el("span", { class: "mono", text: e.at.slice(11, 19) }), el("b", { text: e.tool || `${e.method} ${e.route}` }),
    el("span", { class: "mono", text: `${e.method} ${e.route}` }), el("span", { class: "mono", text: e.token || "" }));
}

async function pollActivity() {
  try {
    const r = await authed(() => get(`/agent/activity?after=${last}`));
    for (const e of r.events) {
      if (seen.has(e.id)) continue;
      seen.add(e.id); last = Math.max(last, e.id); total += 1;
      $("ag-feed").prepend(row(e));
      $("ag-last").textContent = e.tool || e.route;
    }
    $("ag-count").textContent = `${total} calls`;
  } catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
}

async function tokens() {
  const list = (await authed(() => get("/account/tokens"))).filter((t) => !t.revoked);
  $("ag-token").replaceChildren(...list.map((t) => el("option", { value: t.id, text: `${t.name} (${t.prefix}...)` })));
  $("ag-stop").disabled = !list.length;
}

async function sent() {
  const r = await authed(() => get("/agent/messages"));
  $("ag-sent").replaceChildren(...r.messages.map((m) => el("li", { class: "wb-row", "data-message": m.id },
    el("span", { class: "mono", text: m.delivered ? "delivered" : "waiting" }), el("span", { text: m.body }))));
}

$("ag-send").addEventListener("click", async () => {
  const body = $("ag-text").value.trim();
  if (!body) return;
  try { await authed(() => post("/agent/messages", { body })); $("ag-text").value = ""; await sent(); }
  catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
});

$("ag-stop").addEventListener("click", async () => {
  const id = $("ag-token").value;
  if (!id) return;
  try { await authed(() => del(`/account/tokens/${id}`)); say($("ag-msg"), "Token revoked. The agent's next call is refused.", "ok"); await tokens(); }
  catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
});

await tokens();
await pollActivity();
await sent();
setInterval(() => { pollActivity(); sent().catch(() => {}); }, 2000);
