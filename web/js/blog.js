// Blog index: one card per entry of blog/posts.json (image, title, date, description), linking to the post on Medium.
import { el, renderChrome, showEmpty, showError, showLoading } from "./chrome.js";
import { get } from "./api.js";

renderChrome({ current: "blog.html", crumb: "Blog" });
const page = document.getElementById("page-state");
const host = document.getElementById("blog-cards");
const day = new Intl.DateTimeFormat("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

const card = (p) => el("article", { class: "blog-card", "data-slug": p.slug },
  p.image ? el("a", { href: p.url, target: "_blank", rel: "noopener noreferrer", tabindex: "-1", "aria-hidden": "true" },
    el("img", { src: p.image, alt: "", loading: "lazy" })) : null,
  el("div", { class: "blog-body" },
    el("h2", {}, el("a", { href: p.url, target: "_blank", rel: "noopener noreferrer", text: p.title })),
    p.date ? el("div", { class: "muted" }, el("time", { datetime: p.date, text: day.format(new Date(p.date)) })) : null,
    p.description ? el("p", { text: p.description }) : null,
    p.points?.length ? el("ul", {}, ...p.points.map((t) => el("li", { text: t }))) : null));

async function load() {
  showLoading(page, "Loading posts");
  let posts;
  try { posts = await get("/blog/posts.json", { base: "" }); } catch (e) { showError(page, e, load); return; }
  page.replaceChildren();
  const list = [...posts].sort((a, b) => String(b.date ?? "").localeCompare(String(a.date ?? "")));
  if (!list.length) { showEmpty(page, "No posts yet."); return; }
  host.replaceChildren(...list.map(card));
}
load();
