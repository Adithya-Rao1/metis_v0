// Shared page chrome: app bar, footer, loading/empty/error states. Builds DOM with textContent only:
// server data never goes through innerHTML (tests/web/test_static.py enforces it).
import { legalFooter } from "./site_notices.js";
import { api, describeError } from "./api.js";

const NAV = [
  ["app.html", "Projects"], ["model.html", "Models"], ["docking.html", "Molecular docking"], ["mdprep.html", "Molecular dynamics"], ["agent.html", "Agent"], ["blog.html", "Blog"], ["account.html", "Account"], ["contact.html", "Contact us"],
];
// Training-data credit lines taken from model cards (card.datasets[].attribution, written by the registry from the dataset
// manifest). Nothing is hard-coded per dataset: no card, or a card without one, means no line.
export function creditLines(cards) {
  const out = [];
  for (const c of cards) for (const d of c?.datasets ?? []) {
    const t = typeof d?.attribution === "string" ? d.attribution.trim() : "";
    if (t && !out.includes(t)) out.push(t);
  }
  return out;
}
// Fills `host` with "Training data: ..." (or leaves it empty and hidden when there is nothing to credit).
export function showCredits(host, cards) {
  const lines = creditLines(cards);
  host.hidden = !lines.length;
  host.replaceChildren(...(lines.length ? [el("b", { text: "Training data: " }), lines.join(" | ")] : []));
}

export function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "text") e.textContent = v;
    else if (k === "pct") e.style.width = `${Number(v)}%`; // CSSOM, allowed under a strict style-src
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return e;
}

const SVG_NS = "http://www.w3.org/2000/svg";
export function svg(tag, attrs = {}, ...kids) {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids.flat()) if (kid) e.append(kid);
  return e;
}

// GET /config, once per page. Fails closed: any error gives {} (no optional feature is shown).
let configPromise = null;
export function getConfig() {
  if (!configPromise) configPromise = api("GET", "/config").then((c) => (c && typeof c === "object" ? c : {}), () => ({}));
  return configPromise;
}

export function renderChrome({ current, crumb, user = null }) {
  const skip = el("a", { class: "skip", href: "#main", text: "Skip to content" });
  const nav = el("nav", { class: "nav", "aria-label": "Main" },
    NAV.map(([href, label]) => el("a", { href, text: label, ...(href === current ? { "aria-current": "page" } : {}) })));
  // Optional pages appear only when the server says so (strict true).
  getConfig().then((c) => {
    if (c.qsar !== true) return;
    const a = el("a", { href: "qsar.html", text: "QSAR", ...(current === "qsar.html" ? { "aria-current": "page" } : {}) });
    const account = [...nav.querySelectorAll("a")].find((x) => x.getAttribute("href") === "account.html");
    if (account) account.before(a); else nav.append(a);
  });
  if (user && current !== "agent.html") import("./agentdock.js").then((m) => m.mountAgentDock()).catch(() => {});
  const bar = el("header", { class: "appbar" },
    el("a", { class: "brand", href: "index.html" },
      svg("svg", { viewBox: "0 0 128 128", "aria-hidden": "true", width: 24, height: 24 },
        svg("g", { fill: "none", stroke: "currentColor", "stroke-width": 7, "stroke-linejoin": "round", "stroke-linecap": "round" },
          svg("path", { d: "M112.4 63.9 88.1 105.9 39.6 105.9 15.4 63.9 39.6 21.9 88.1 21.9Z" }),
          svg("path", { d: "M104 63.9 83.9 98.6M43.8 98.6 23.8 63.9M43.8 29.1 83.9 29.1" }))),
      "Metis"),
    el("span", { class: "crumb", text: crumb || "" }), el("span", { class: "sp" }), nav);
  if (user) {
    bar.append(el("span", { class: "chip", "data-testid": "tier", text: `${user.tier} account` }),
      el("button", { class: "btn small", type: "button", id: "logout", text: "Log out", onclick: async () => {
        try { await api("POST", "/auth/logout"); } catch (e) { /* idempotent */ }
        location.replace("auth.html");
      } }));
  }
  document.body.prepend(skip, bar);
  document.body.append(legalFooter());
  const main = document.querySelector("main");
  if (main) main.id = "main";
}

export const qs = (k, d = null) => new URLSearchParams(location.search).get(k) ?? d;
export const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const qsId = (k) => { const v = qs(k); return v && UUID_RE.test(v) ? v.toLowerCase() : null; };

// ---- states: every data region has loading, empty and error (with retry) ----
export function stateBox(kind, message, { retry = null, id = null } = {}) {
  const box = el("div", { class: `state state-${kind}`, role: kind === "error" ? "alert" : "status", "data-state": kind, id },
    el("span", { text: message }));
  if (retry) box.append(" ", el("button", { class: "btn small", type: "button", text: "Try again", onclick: retry }));
  return box;
}
export const showLoading = (host, what = "Loading") => host.replaceChildren(stateBox("loading", `${what}...`));
export const showEmpty = (host, message) => host.replaceChildren(stateBox("empty", message));
export function showError(host, err, retry) {
  host.replaceChildren(stateBox("error", describeError(err).message, { retry }));
}

// A message line beside a form. kind: "error" | "ok".
export function say(node, message, kind = "ok") {
  node.textContent = message;
  node.dataset.kind = kind;
}

// Marks each named input invalid (aria-invalid) and ties its message to it (aria-describedby, keeping any hint it already had).
// alert: false when the caller moves focus to the field, which then reads the message itself (avoids a double announcement).
export function showFieldErrors(form, fields, { alert = true } = {}) {
  form.querySelectorAll(".field-error").forEach((n) => n.remove());
  form.querySelectorAll("[aria-invalid]").forEach((i) => {
    i.removeAttribute("aria-invalid");
    if (i.dataset.baseDesc) i.setAttribute("aria-describedby", i.dataset.baseDesc); else i.removeAttribute("aria-describedby");
  });
  for (const [name, msg] of Object.entries(fields || {})) {
    const input = form.querySelector(`[name="${CSS.escape(name)}"]`);
    if (!input) continue;
    if (input.dataset.baseDesc === undefined) input.dataset.baseDesc = input.getAttribute("aria-describedby") || "";
    const id = `${form.id || "form"}-${name}-error`;
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", [input.dataset.baseDesc, id].filter(Boolean).join(" "));
    input.after(el("span", { class: "field-error", id, role: alert ? "alert" : false, text: msg }));
  }
}

// A modal confirmation (native <dialog>). Resolves true on confirm. `typed`: the user must type this word first.
export function confirmDialog({ title, body, okLabel = "Delete", typed = null, extra = null }) {
  return new Promise((resolve) => {
    const input = typed ? el("input", { id: "cd-typed", autocomplete: "off", "aria-label": `Type ${typed} to confirm` }) : null;
    const ok = el("button", { class: "btn primary", type: "button", id: "cd-ok", text: okLabel, disabled: !!typed });
    const cancel = el("button", { class: "btn", type: "button", id: "cd-cancel", text: "Cancel" });
    const dlg = el("dialog", { "aria-labelledby": "cd-h" },
      el("h2", { id: "cd-h", text: title }), el("p", { text: body }),
      typed ? el("div", { class: "field" }, el("label", { for: "cd-typed", text: `Type ${typed} to confirm` }), input) : null,
      extra, el("div", { class: "inline mt8" }, cancel, ok));
    if (input) input.addEventListener("input", () => { ok.disabled = input.value !== typed; });
    const done = (v) => { dlg.close(); dlg.remove(); resolve(v); };
    ok.addEventListener("click", () => done(true));
    cancel.addEventListener("click", () => done(false));
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(false); });
    document.body.append(dlg);
    dlg.showModal();
  });
}

// A modal asking for one line of text (rename). Resolves with the trimmed text, or null when cancelled.
export async function askName({ title, label, value = "", okLabel = "Save", max = 200 }) {
  const input = el("input", { id: "cd-name", value, maxlength: String(max), autocomplete: "off" });
  const ok = await confirmDialog({ title, body: "Names are shown only to you.", okLabel, extra: el("div", { class: "field" }, el("label", { for: "cd-name", text: label }), input) });
  const v = input.value.trim();
  return ok && v ? v : null;
}

export const fmtDate = (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? "" : d.toISOString().slice(0, 10); };
