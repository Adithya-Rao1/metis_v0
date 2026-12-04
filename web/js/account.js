// Account: email and type, data export (GET /account/data), account deletion (DELETE /account/data).
import { el, renderChrome, say, confirmDialog } from "./chrome.js";
import { api, authed, describeError, del, requireSession, saveBlob } from "./api.js";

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

load();
