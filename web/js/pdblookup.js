// "Fetch" beside a PDB ID field: looks the entry up through /dockprep/pdb and says plainly whether it was found.
import { say } from "./chrome.js";
import { authed, describeError, get } from "./api.js";

const ID_RE = /^[0-9][A-Za-z0-9]{3}$/;

const SVG = "http://www.w3.org/2000/svg";
function checkIcon() {
  const svg = document.createElementNS(SVG, "svg"), path = document.createElementNS(SVG, "path");
  svg.setAttribute("viewBox", "0 0 16 16"); svg.setAttribute("width", "14"); svg.setAttribute("height", "14"); svg.setAttribute("aria-hidden", "true");
  for (const [k, v] of Object.entries({ d: "M3 8.5l3.2 3.2L13 4.8", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round" })) path.setAttribute(k, v);
  svg.append(path);
  return svg;
}

export function wirePdbLookup({ input, button, status, onFound }) {
  const mark = document.createElement("span");
  mark.className = "fetch-ok"; mark.hidden = true; mark.setAttribute("role", "img"); mark.setAttribute("aria-label", "Fetched");
  mark.append(checkIcon());
  button.after(mark);
  input.addEventListener("input", () => { mark.hidden = true; });
  const run = async () => {
    const id = input.value.trim().toUpperCase();
    if (!ID_RE.test(id)) { say(status, "A PDB ID is 4 characters, for example 1M17.", "error"); return; }
    button.disabled = true; mark.hidden = true; say(status, "Fetching...", "ok");
    try {
      const r = await authed(() => get(`/dockprep/pdb/${encodeURIComponent(id)}`));
      say(status, "", "ok"); mark.hidden = false;
      onFound?.(r);
    } catch (e) {
      const d = e && e.status === 404 ? "No such entry." : e && e.status === 429 ? describeError(e).message : "";
      say(status, `Could not fetch ${id}. ${d}`.trim(), "error");
    } finally { button.disabled = false; }
  };
  button.addEventListener("click", run);
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); run(); } });
}
