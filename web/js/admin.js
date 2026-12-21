// Owner dashboard: aggregate counts from GET /admin/overview and the account list from GET /admin/users.
import { el, fmtDate, renderChrome, showError, showLoading, stateBox } from "./chrome.js";
import { ApiError, get, requireSession, saveBlob } from "./api.js";

const $ = (id) => document.getElementById(id);
const user = await requireSession();
renderChrome({ current: "admin.html", crumb: "Admin", user });
const page = $("page-state");
const CSV_FILE = "metis_admin_accounts.csv";
const CSV_COLUMNS = ["email", "joined_at", "email_verified", "tier", "projects", "compounds", "predictions", "last_active"];
const FORMULA_START = /^[=+\-@\t\r]/;

load();

async function load() {
  showLoading(page, "Loading");
  let overview, users;
  try {
    [overview, users] = await Promise.all([get("/admin/overview"), get("/admin/users")]);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) page.replaceChildren(stateBox("empty", "Not found."));
    else showError(page, e, load);
    return;
  }
  page.replaceChildren();
  $("ad-view").hidden = false;
  renderTiles(overview);
  renderSignups(overview.signups_by_day);
  renderTiers(overview.accounts_by_tier);
  renderModels(overview.predictions_by_endpoint);
  renderJobs(overview.jobs_by_kind_state_30d);
  startAccounts(users.users);
}

const fmtInt = (n) => Number(n).toLocaleString("en-US");

function grid(label, columns, rows) {
  if (!rows.length) return stateBox("empty", "None.");
  const align = (i) => (columns[i][1] ? "ad-num" : null);
  const head = el("tr", {}, columns.map(([name], i) => el("th", { scope: "col", class: align(i), text: name })));
  const body = rows.map((r) => el("tr", {}, r.map((v, i) => el("td", { class: align(i), text: typeof v === "number" ? fmtInt(v) : v }))));
  return el("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": label },
    el("table", { "aria-label": label }, el("thead", {}, head), el("tbody", {}, body)));
}

function renderTiles(o) {
  const tiles = [
    ["Accounts", o.accounts_total], ["Verified", o.accounts_verified], ["Active 7 days", o.active_users_7d],
    ["Active 30 days", o.active_users_30d], ["Projects", o.projects_total], ["Compounds", o.compounds_total],
    ["Predictions", o.predictions_total],
  ];
  $("ad-tiles").replaceChildren(...tiles.map(([label, n]) =>
    el("div", { class: "ad-tile" }, el("dt", { text: label }), el("dd", { text: fmtInt(n) }))));
}

function renderSignups(days) {
  const max = Math.max(1, ...days.map((d) => d.count));
  $("ad-bars").replaceChildren(...days.map((d) => {
    const bar = el("div", { class: "ad-bar", title: `${d.day}: ${d.count}` });
    bar.style.height = `${(100 * d.count) / max}%`;
    return bar;
  }));
  $("ad-axis").replaceChildren(el("span", { text: days[0].day }), el("span", { text: `Maximum ${max}` }), el("span", { text: days.at(-1).day }));
}

function renderTiers(tiers) {
  $("ad-tier").replaceChildren(grid("Accounts by tier", [["Tier"], ["Accounts", true]],
    Object.entries(tiers)));
}

function renderModels(byEndpoint) {
  const rows = Object.entries(byEndpoint).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  $("ad-models").replaceChildren(grid("Predictions by model", [["Model"], ["Predictions", true]], rows));
}

function renderJobs(jobs) {
  $("ad-jobs").replaceChildren(grid("Jobs, last 30 days", [["Kind"], ["State"], ["Jobs", true]],
    jobs.map((j) => [j.kind, j.state, j.count])));
}

const csvCell = (v) => {
  const s = v == null ? "" : String(v);
  return `"${(FORMULA_START.test(s) ? `'${s}` : s).replaceAll('"', '""')}"`;
};
const toCsv = (rows) => [CSV_COLUMNS, ...rows.map((u) => CSV_COLUMNS.map((k) => u[k]))].map((r) => r.map(csvCell).join(",")).join("\r\n") + "\r\n";

function startAccounts(users) {
  let shown = users;
  const draw = () => {
    const q = $("ad-filter").value.trim().toLowerCase();
    shown = users.filter((u) => u.email.includes(q));
    $("ad-count").textContent = `${fmtInt(shown.length)} of ${fmtInt(users.length)}`;
    $("ad-users").replaceChildren(grid("Accounts",
      [["Email"], ["Joined"], ["Verified"], ["Tier"], ["Projects", true], ["Compounds", true], ["Predictions", true], ["Last active"]],
      shown.map((u) => [u.email, fmtDate(u.joined_at), u.email_verified ? "Yes" : "No", u.tier, u.projects, u.compounds, u.predictions,
        u.last_active ? fmtDate(u.last_active) : "None"])));
  };
  $("ad-filter").addEventListener("input", draw);
  $("ad-csv").addEventListener("click", () => saveBlob(new Blob([toCsv(shown)], { type: "text/csv" }), CSV_FILE));
  draw();
}
