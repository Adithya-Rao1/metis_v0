// Lead Studio is off in the preview. The page only starts when the server reports it as enabled (GET /api/config);
// otherwise it shows a plain "not available" message and loads none of the studio's scripts. Any failure means off.
import { api } from "../../js/api.js";

// Moved here from the shared chrome: only Lead Studio asks the server whether it is on.
async function leadStudioEnabled() {
  try { return (await api("GET", "/config")).lead_studio === true; } catch (e) { return false; }
}

const MODULES = ["./main.js", "./boot.js", "./library/library.js", "./stopsave.js", "./adapt/adapt.js"];

function showUnavailable() {
  document.title = "Lead Studio is not available | Metis";
  const note = document.createElement("main");
  note.className = "panel";
  note.setAttribute("data-testid", "lead-unavailable");
  const h = document.createElement("h1");
  h.textContent = "Lead Studio is not available";
  const p = document.createElement("p");
  p.textContent = "This feature is not part of the current preview.";
  const a = document.createElement("a");
  a.href = "../app.html";
  a.textContent = "Back to Metis projects";
  note.append(h, p, a);
  document.body.replaceChildren(note);
}

if (await leadStudioEnabled()) {
  for (const m of MODULES) await import(m);
} else {
  showUnavailable();
}
