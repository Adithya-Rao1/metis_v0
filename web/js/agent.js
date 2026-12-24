// Live agent activity (GET /agent/activity), instructions for the agent (POST /agent/messages) and Stop (revokes a token).
import { el, renderChrome, say } from "./chrome.js";
import { api, authed, del, describeError, get, post, requireSession } from "./api.js";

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

async function commands() {
  const r = await authed(() => get("/agent/commands"));
  $("cmd-list").replaceChildren(...r.commands.map((c) => el("li", { class: "wb-row", "data-command": c.name },
    el("b", { class: "mono", text: `/mcp__metis__${c.name}` }), el("span", { text: c.description }),
    el("button", { class: "btn small", type: "button", text: "Edit", onclick: () => {
      $("cmd-name").value = c.name; $("cmd-desc").value = c.description; $("cmd-body").value = c.template;
    } }),
    el("button", { class: "btn small", type: "button", text: "Delete", onclick: async () => {
      try { await authed(() => del(`/agent/commands/${c.id}`)); await commands(); } catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
    } }))));
}

$("cmd-save").addEventListener("click", async () => {
  try {
    await authed(() => api("PUT", "/agent/commands", { json: { name: $("cmd-name").value.trim(), description: $("cmd-desc").value.trim(), template: $("cmd-body").value } }));
    for (const id of ["cmd-name", "cmd-desc", "cmd-body"]) $(id).value = "";
    await commands();
  } catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
});

async function notes() {
  const r = await authed(() => get("/agent/knowledge"));
  $("kn-list").replaceChildren(...r.notes.map((n) => el("li", { class: "wb-row", "data-note": n.id },
    el("b", { text: n.title }), el("span", { class: "mono", text: `${n.size.toLocaleString("en-US")} characters` }),
    el("button", { class: "btn small", type: "button", text: "Delete", onclick: async () => {
      try { await authed(() => del(`/agent/knowledge/${n.id}`)); await notes(); } catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
    } }))));
}

$("kn-file").addEventListener("change", async (ev) => {
  const f = ev.target.files[0];
  if (!f) return;
  if (f.size > 50000) { say($("ag-msg"), "File is larger than 50,000 characters.", "error"); return; }
  $("kn-body").value = await f.text();
  if (!$("kn-title").value) $("kn-title").value = f.name.replace(/\.[^.]+$/, "");
});

$("kn-save").addEventListener("click", async () => {
  try {
    await authed(() => post("/agent/knowledge", { title: $("kn-title").value.trim(), body: $("kn-body").value }));
    for (const id of ["kn-title", "kn-body"]) $(id).value = "";
    $("kn-file").value = "";
    await notes();
  } catch (e) { say($("ag-msg"), describeError(e).message, "error"); }
});

await tokens();
await commands().catch(() => {});
await notes().catch(() => {});
await pollActivity();
await sent();
setInterval(() => { pollActivity(); sent().catch(() => {}); }, 2000);
