// Model and data page, from GET /models (public).
import { creditLines, el, qs, renderChrome, showEmpty, showError, showLoading } from "./chrome.js";
import { get } from "./api.js";
import { coverageRows, flatten, fmt, modelCard, tbl } from "./modelcards.js";

const $ = (id) => document.getElementById(id);
let user = null;
try { user = await get("/auth/me"); } catch (e) { user = null; }
renderChrome({ current: "model.html", crumb: "Models", user });
const rep = $("report");

async function load() {
  showLoading(rep, "Loading models");
  let data;
  try { data = await get("/models"); } catch (e) { return showError(rep, e, load); }
  const models = data.models;
  if (!models.length) {
    $("picker").replaceChildren();
    showEmpty(rep, "No models published");
    rep.firstChild.id = "no-models";
    return;
  }
  const want = qs("e");
  const m = want ? models.find((x) => x.endpoint === want) : null;
  if (!m) return list(models);
  document.title = `${m.endpoint} model | Metis`;
  $("h").textContent = `Model and data page (${m.endpoint})`;
  document.querySelector(".crumb").textContent = `Models / ${m.endpoint}`;
  $("picker").replaceChildren(el("a", { href: "model.html", text: "All models" }),
    ...models.map((x) => el("a", { href: `model.html?e=${encodeURIComponent(x.endpoint)}`, ...(x.endpoint === m.endpoint ? { "aria-current": "page" } : {}), text: x.endpoint })));
  render(m);
}

function list(models) {
  document.title = "Models | Metis";
  $("h").textContent = "Models";
  $("picker").replaceChildren();
  rep.replaceChildren(el("div", { class: "mgrid", id: "model-cards" }, models.map((x) =>
    modelCard(x, { actions: el("a", { class: "btn small primary", href: "app.html", text: "Use in a project" }) }))));
}

const safeUrl = (u) => { try { const x = new URL(u); return x.protocol === "https:" || x.protocol === "http:" ? x.href : null; } catch (e) { return null; } };

function render(m) {
  const keys = [...new Set(m.datasets.flatMap((d) => Object.keys(d)))].filter((k) => k !== "attribution"); // the credit line is shown below the table, not as a column
  const credits = creditLines([m]);
  const nums = flatten(m.benchmark).filter(([, v]) => typeof v === "string" && v !== "" && !Number.isNaN(Number(v))).slice(0, 4);
  const nominal = Math.max(...Object.values(m.coverage_by_n).map(Number), 0.9);
  const covNs = Object.keys(m.coverage_by_n).sort((a, b) => Number(a) - Number(b));
  const covChart = el("div", { class: "covchart", role: "img", "aria-label": "Held-out coverage by ensemble size" },
    covNs.map((n) => {
      const v = Number(m.coverage_by_n[n]), fill = el("i"); fill.style.width = `${Math.min(100, Math.max(0, v * 100)).toFixed(1)}%`;
      return el("div", { class: "covrow" }, el("span", { class: "mono", text: `N ${n}` }), el("span", { class: "covbar" }, fill), el("span", { class: "mono", text: fmt(v) }));
    }));
  rep.replaceChildren(
    nums.length ? el("div", { class: "tiles", "data-testid": "benchmark-tiles" }, nums.map(([k, v]) => el("div", { class: "tile" }, el("span", { class: "tv mono", text: fmt(Number(v)) }), el("span", { class: "tk", text: k.replace(/[._]/g, " ") })))) : null,
    el("div", { class: "rgrid" },
      el("div", { class: "rcard" }, el("span", { class: "t", text: "Endpoint and version" }), el("span", { class: "n", text: m.endpoint }), el("span", { class: "legend", text: `version ${m.version} | ${m.kind}${m.units ? " | " + m.units : ""}` })),
      typeof m.higher_is_better === "boolean" ? el("div", { class: "rcard", "data-testid": "direction" }, el("span", { class: "t", text: "Better when the value is" }), el("span", { class: "n", text: m.higher_is_better ? "higher" : "lower" })) : null,
      el("div", { class: "rcard", "data-testid": "split" }, el("span", { class: "t", text: "Split used for evaluation" }), el("span", { class: "n", text: m.split_type })),
      el("div", { class: "rcard", "data-testid": "default-range" }, el("span", { class: "t", text: "Default ranking range (training data min to max)" }), el("span", { class: "n mono", text: `${fmt(m.default_range[0])} to ${fmt(m.default_range[1])}` }))),
    el("h2", { id: "datasets", text: "Training datasets and licences" }),
    tbl("Datasets", keys, m.datasets.map((d) => keys.map((k) => {
      const v = d[k];
      if (k === "url" || k === "source_url") { const h = safeUrl(v); return h ? el("a", { href: h, rel: "noopener noreferrer", target: "_blank", text: String(v) }) : fmt(v); }
      return fmt(v);
    })), "datasets-table"),
    credits.length ? el("div", { class: "note-box", id: "data-attribution", "data-testid": "data-attribution" }, el("b", { text: "Data attribution" }), credits.map((t) => el("p", { class: "legend", text: t }))) : null,
    el("h2", { id: "how-computed", text: "Benchmark against baselines" }),
    flatten(m.benchmark).length ? tbl(`Held-out ${m.split_type} split`, ["Metric", "Value"], flatten(m.benchmark), "benchmark-table") : el("p", { class: "legend", text: "No benchmark metrics" }),
    el("h2", { id: "coverage", text: "Coverage and runtime at each ensemble size" }),
    covChart,
    tbl("Coverage and runtime", ["Ensemble size N", "Held-out coverage", "Median calibration width", "Runtime (s)"],
      coverageRows(m), "coverage-table"),
    el("div", { class: "note-box", id: "limitations" }, el("b", { text: "Known limitations" }), el("br"), m.limitations),
    el("p", { class: "legend", "data-testid": "weights-hash", text: `Model weights sha256: ${m.weights_sha256}` }));
}
load();
