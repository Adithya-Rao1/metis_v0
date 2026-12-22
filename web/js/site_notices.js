// Site footer, shared by every page: the signed-in screens (via chrome.js) and the pages that have no app bar
// (home, auth, legal). Imports nothing from the API client, so a static page can load it on its own.
// `up` is the path back to the site root ("" for top-level pages, "../" for legal/). Plain text only (textContent).

function node(tag, attrs, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  return e;
}

// Links to the legal pages.
export function legalFooter({ up = "" } = {}) {
  const links = node("span", { "data-testid": "legal-links" });
  [["legal/terms.html", "Terms"], ["legal/privacy.html", "Privacy"], ["legal/disclaimer.html", "Disclaimer"]].forEach(([href, label], i) => {
    if (i) links.append(" · ");
    links.append(node("a", { href: up + href }, label));
  });
  const foot = node("footer", { class: "site-foot" });
  foot.append(links);
  return foot;
}

// For pages without chrome.js: footer last in <body>.
export function addSiteNotices(opts = {}) {
  document.body.append(legalFooter(opts));
}
