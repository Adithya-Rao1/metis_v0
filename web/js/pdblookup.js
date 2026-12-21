// "Fetch" beside a PDB ID field: looks the entry up through /dockprep/pdb and says plainly whether it was found.
import { say } from "./chrome.js";
import { authed, describeError, get } from "./api.js";

const ID_RE = /^[0-9][A-Za-z0-9]{3}$/;

export function wirePdbLookup({ input, button, status, onFound }) {
  const run = async () => {
    const id = input.value.trim().toUpperCase();
    if (!ID_RE.test(id)) { say(status, "A PDB ID is 4 characters, for example 1M17.", "error"); return; }
    button.disabled = true; say(status, "Fetching...", "ok");
    try {
      const r = await authed(() => get(`/dockprep/pdb/${encodeURIComponent(id)}`));
      say(status, "", "ok");
      onFound?.(r);
    } catch (e) {
      const d = e && e.status === 404 ? "No such entry." : e && e.status === 429 ? describeError(e).message : "";
      say(status, `Could not fetch ${id}. ${d}`.trim(), "error");
    } finally { button.disabled = false; }
  };
  button.addEventListener("click", run);
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); run(); } });
}
