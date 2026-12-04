// Beta banner and legal footer, shared by every page: the signed-in screens (via chrome.js) and the pages that have no
// app bar (home, auth, legal). Imports nothing from the API client, so a static page can load it on its own.
// `up` is the path back to the site root ("" for top-level pages, "../" for legal/). Plain text only (textContent).
import { DISCLAIMER } from "./legal_text.js";
import { BETA_NOTICE } from "./notices.js";

function node(tag, attrs, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  return e;
}

export function betaBanner() {
  return node("div", { class: "beta-notice", role: "note", "data-testid": "beta-notice" }, BETA_NOTICE);
}

// compact: links only (the home page has no room for the full paragraph; the links go to the full disclaimer).
export function legalFooter({ up = "", compact = false } = {}) {
  const links = node("span", { "data-testid": "legal-links" }, "Predictions are model estimates, not measurements. ");
  [["legal/disclaimer.html", "Disclaimer (draft)"], ["legal/terms.html", "Terms (draft)"], ["legal/privacy.html", "Privacy (draft)"]].forEach(([href, label], i) => {
    if (i) links.append(" | ");
    links.append(node("a", { href: up + href }, label));
  });
  const foot = node("footer", { class: "site-foot" });
  if (!compact) foot.append(node("p", { class: "disclaimer", "data-testid": "disclaimer" }, DISCLAIMER));
  foot.append(links);
  return foot;
}

// For pages without chrome.js: banner first in <body>, footer last.
export function addSiteNotices(opts = {}) {
  document.body.prepend(betaBanner());
  document.body.append(legalFooter(opts));
}
