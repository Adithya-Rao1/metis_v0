// Account: email and type, data export (GET /account/data), account deletion (DELETE /account/data).
import { el, renderChrome, say, confirmDialog } from "./chrome.js";
import { api, authed, describeError, del, get, post, requireSession, saveBlob } from "./api.js";

const $ = (id) => document.getElementById(id);
const user = await requireSession();
renderChrome({ current: "account.html", crumb: "Account / Data", user });
const page = $("page-state");

function load() {
  page.replaceChildren();
  $("acct-frame").hidden = false;
  $("acct-email").textContent = user.email || "not available";
  $("acct-tier").textContent = `${user.tier}${user.email_verified ? ", email verified" : ""}`;
}

$("export-data").addEventListener("click", async () => {
  const msg = $("export-msg");
  say(msg, "Preparing your export...", "ok");
  try {
    const r = await authed(() => api("GET", "/account/data", { blob: true }));
    saveBlob(r.blob, r.filename || "metis-export.json");
    say(msg, "Downloaded.", "ok");
  } catch (e) { say(msg, describeError(e).message, "error"); }
});

$("del-all").addEventListener("click", async () => {
  const pw = el("input", { id: "del-pass", type: "password", autocomplete: "current-password", "aria-label": "Your password" });
  const ok = await confirmDialog({ title: "Delete my account", typed: "DELETE", okLabel: "Delete everything",
    body: "This permanently removes your account, projects, compounds, predictions, measurements and notes. Backups are purged within 30 days. Enter your password and type DELETE.",
    extra: el("div", { class: "field" }, el("label", { for: "del-pass", text: "Password" }), pw) });
  if (!ok) return;
  const msg = $("del-msg");
  try {
    await authed(() => del("/account/data", { password: pw.value }));
    location.replace("index.html");
  } catch (e) { say(msg, describeError(e).message, "error"); }
});

async function tokens() {
  const list = await authed(() => get("/account/tokens"));
  $("tok-list").replaceChildren(...list.map((t) => el("li", { class: "wb-row", "data-token": t.id },
    el("span", { class: "mono", text: `${t.prefix}...` }), el("b", { text: t.name }),
    el("span", { class: "mono", text: t.scopes.join(" ") }),
    el("span", { class: "mono", text: t.revoked ? "revoked" : `expires ${t.expires_at.slice(0, 10)}` }),
    el("span", { class: "mono", text: t.last_used_at ? `used ${t.last_used_at.slice(0, 10)}` : "never used" }),
    t.revoked ? null : el("button", { class: "btn small", type: "button", text: "Revoke", onclick: async () => {
      try { await authed(() => del(`/account/tokens/${t.id}`)); await tokens(); } catch (e) { say($("tok-msg"), describeError(e).message, "error"); }
    } }))));
}

$("tok-create").addEventListener("click", async () => {
  const scopes = ["read", ...["write", "run"].filter((k) => $(`tok-${k}`).checked)];
  try {
    const r = await authed(() => post("/account/tokens", { name: $("tok-name").value.trim(), scopes, days: Number($("tok-days").value) }));
    $("tok-value").value = r.token; setCmds(r.token); $("tok-new").hidden = false; $("tok-name").value = "";
    say($("tok-msg"), "", "ok");
    await tokens();
  } catch (e) { say($("tok-msg"), describeError(e).message, "error"); }
});
$("tok-copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("tok-value").value); say($("tok-msg"), "Copied.", "ok"); } catch { $("tok-value").select(); }
});

const MCP = `${location.origin}/api/mcp`;
const setCmds = (tok) => {
  $("cmd-claude").textContent = `claude mcp add --transport http metis ${MCP} --header "Authorization: Bearer ${tok}"`;
  $("cmd-codex").textContent = `export METIS_TOKEN=${tok}\ncodex mcp add metis --url ${MCP} --bearer-token-env-var METIS_TOKEN`;
};
setCmds("<token>");

load();
tokens().catch(() => {});
