"""Advanced inspection: PROPKA pKa values for the titratable residues and the chain ends the standard flow would cap, so the
editor can show what the tool will decide before the user overrides it. Runs on the same host as `prepare` (needs propka)."""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - fixed argv, no shell
from pathlib import Path

from .changelog import ChangeLog

PROPKA_TIMEOUT_S = 240
SUMMARY = re.compile(r"^\s+([A-Z]{3})\s+(-?\d+)\s+(\w)\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s|$)")
GROUPS = {"ASP", "GLU", "HIS", "LYS", "CYS"}


def suggested(resname: str, pka: float, ph: float) -> str:
    """The state PROPKA's value implies at this pH (Amber names). Histidine: HIP when protonated, else neutral (HID or HIE)."""
    if resname == "ASP":
        return "ASH" if pka > ph else "ASP"
    if resname == "GLU":
        return "GLH" if pka > ph else "GLU"
    if resname == "HIS":
        return "HIP" if pka > ph else "HIE"
    if resname == "LYS":
        return "LYS" if pka > ph else "LYN"
    return "CYS" if pka > ph else "CYM"


def parse_summary(text: str, ph: float) -> list[dict]:
    i = text.find("SUMMARY OF THIS PREDICTION")
    out = []
    for ln in text[i:].splitlines() if i >= 0 else []:
        m = SUMMARY.match(ln)
        if m and m.group(1) in GROUPS:
            pka, model = float(m.group(4)), float(m.group(5))
            out.append({"chain": m.group(3), "resnum": int(m.group(2)), "resname": m.group(1), "pka": pka, "model_pka": model,
                        "state": suggested(m.group(1), pka, ph), "shifted": abs(pka - model) >= 1.0 or (pka - ph) * (model - ph) < 0})
    return out


def run_propka(pdb: Path, ph: float) -> list[dict]:
    exe = shutil.which("propka3")
    if exe is None:
        raise RuntimeError("propka is not installed on this server.")
    r = subprocess.run([exe, "--pH", str(ph), pdb.name], cwd=pdb.parent, capture_output=True, text=True, timeout=PROPKA_TIMEOUT_S)  # nosec B603
    pka = pdb.with_suffix(".pka")
    if r.returncode != 0 or not pka.exists():
        raise RuntimeError("PROPKA failed on this structure.")
    return parse_summary(pka.read_text(errors="replace"), ph)


def run(d: Path, p: dict) -> dict:
    from . import protein
    from .fetch import fetch_entry
    from .inspect import inspect, load

    src = next((d / n for n in ("input.cif", "input.pdb") if (d / n).exists()), None)
    pid = (p.get("pdb_id") or "").upper()
    if src is None:
        src = fetch_entry(pid, d)
    st = load(src)
    rep = inspect(st, pid or src.stem.upper(), bool(p.get("strip_glycans", False)))
    ph = float(p.get("ph", 7.0))
    work = d / "adv"
    work.mkdir(exist_ok=True)
    chains = p.get("chains") or None
    protein.extract_protein(st, chains, work / "raw.pdb", ChangeLog())
    titratable = run_propka(work / "raw.pdb", ph)
    ends = [{"chain": c, "n_truncated": t[0], "c_truncated": t[1]} for c, t in sorted(rep.truncated.items()) if not chains or c in chains]
    return {"ph": ph, "titratable": titratable, "termini": ends, "disulfides": [list(x) for x in rep.disulfides]}
