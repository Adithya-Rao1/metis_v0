"""Protein side of preparation: extract chains, protonate with PDB2PQR/PROPKA, cap truncated ends and chain breaks."""

from __future__ import annotations

import copy
import math
import shutil
import subprocess
from pathlib import Path

import gemmi
import numpy as np

from .audit.api import decision_at
from .audit.schema import AuditReport
from .changelog import ChangeLog
from .inspect import SELENO, Report


def extract_protein(st: gemmi.Structure, chains: list[str] | None, out: Path, log: ChangeLog) -> list[str]:
    """Write the selected protein chains (standard residues only, waters/ligands/ions removed) as a PDB."""
    new = gemmi.Structure()
    new.cell, new.spacegroup_hm = st.cell, st.spacegroup_hm
    model = gemmi.Model("1")
    kept = []
    for ch in st[0]:
        poly = ch.get_polymer()
        if not len(poly) or (chains and ch.name not in chains):
            continue
        nc = gemmi.Chain(ch.name)
        for r in poly:
            r = copy.deepcopy(r)
            if r.name in SELENO:
                log.add(
                    "Protein",
                    "Selenomethionine",
                    [("Residue", f"{r.name} {r.seqid.num}"), ("Chain", ch.name), ("Converted to", "MET")],
                )
                r.name, r.het_flag = SELENO[r.name], "A"
                for a in r:
                    if a.name == "SE":
                        a.name, a.element = "SD", gemmi.Element("S")
            nc.add_residue(r)
        model.add_chain(nc)
        kept.append(ch.name)
    new.add_model(model)
    new.setup_entities()
    new.write_pdb(str(out))
    removed = sum(1 for ch in st[0] for r in ch if r.het_flag == "H")
    log.add(
        "Protein",
        "Chain selection",
        [
            ("Chains kept", ", ".join(kept)),
            ("Hetero residues removed", f"{removed} (waters, ligands, ions, additives)"),
            ("Ligand", "re-added separately"),
        ],
    )
    return kept


def protonate(inp: Path, out_pdb: Path, ph: float, log: ChangeLog) -> None:
    exe = shutil.which("pdb2pqr")
    if exe is None:
        raise RuntimeError("pdb2pqr is not installed; it is required for protonation (pip install pdb2pqr).")
    cmd = [
        exe,
        "--ff",
        "AMBER",
        "--ffout",
        "AMBER",
        "--with-ph",
        str(ph),
        "--titration-state-method",
        "propka",
        "--keep-chain",
        "--pdb-output",
        str(out_pdb),
        str(inp),
        str(out_pdb.with_suffix(".pqr")),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    (out_pdb.parent / "pdb2pqr.log").write_text(r.stdout + r.stderr)
    if r.returncode != 0 or not out_pdb.exists():
        raise RuntimeError("PDB2PQR failed; see pdb2pqr.log in the work directory.")
    names = {}
    for ln in out_pdb.read_text().splitlines():
        if ln.startswith("ATOM") and ln[12:16].strip() in ("CA",):
            names[ln[17:20]] = names.get(ln[17:20], 0) + 1
    states = {k: v for k, v in names.items() if k in ("HID", "HIE", "HIP", "ASH", "GLH", "LYN", "CYX", "CYM")}
    log.add(
        "Protein",
        "Protonation",
        [
            ("Method", "PROPKA via PDB2PQR"),
            ("Residue naming", "AMBER"),
            ("pH", ph),
            ("Non-default states", ", ".join(f"{k} \u00d7{v}" for k, v in states.items()) or "none"),
        ],
    )


def _unit(v):
    return v / np.linalg.norm(v)


def _place(a, b, c, bond, angle, dihedral):
    """Position d with |c-d|=bond, angle(b,c,d)=angle and dihedral(a,b,c,d)=dihedral (degrees)."""
    ang, dih = math.radians(angle), math.radians(dihedral)
    bc = _unit(c - b)
    n = _unit(np.cross(b - a, bc))
    m = np.cross(n, bc)
    d2 = np.array(
        [-bond * math.cos(ang), bond * math.sin(ang) * math.cos(dih), bond * math.sin(ang) * math.sin(dih)]
    )
    return c + d2[0] * bc + d2[1] * m + d2[2] * n


def _fmt(serial, name, res, chain, resid, xyz, el):
    nm = name if len(name) >= 4 else " " + name
    return f"ATOM  {serial:5d} {nm:<4} {res:>3} {chain}{resid:4d}    {xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}  1.00  0.00          {el:>2}"


def _cap_end(
    audit: AuditReport | None, log: ChangeLog, chain: str, end: str, truncated: bool, lo: float, hi: float
) -> bool:
    if not truncated:
        return False
    option = decision_at(audit, "terminus_truncated", chain, lo, hi)
    if option in ("cap", "keep_native"):
        return option == "cap"
    log.decision("terminus_truncated", "default_cap", {"chain": chain, "end": end})
    return True


def resolve_termini(
    report: Report, audit: AuditReport | None, chains: list[str] | None, log: ChangeLog
) -> dict[str, tuple[bool, bool]]:
    """Per chain (cap N, cap C): a recorded decision wins, otherwise a truncated end is capped and logged as a default."""
    out = {}
    for ch, (n_trunc, c_trunc) in report.truncated.items():
        if chains and ch not in chains:
            continue
        first, last, _ = report.protein_chains[ch]
        out[ch] = (
            _cap_end(audit, log, ch, "N", n_trunc, -math.inf, first),
            _cap_end(audit, log, ch, "C", c_trunc, last, math.inf),
        )
    return out


def cap_and_split(
    prot_h: Path,
    out: Path,
    log: ChangeLog,
    truncated: dict[str, tuple[bool, bool]],
    audit: AuditReport | None,
) -> None:
    """Split chains at breaks (N(i+1)-C(i) > 2.0 A) and cap: truncated ends and every internal break get ACE/NME.
    Native termini keep their charged ends. Each fragment is its own TER-terminated unit. A break without a "cap"
    decision is capped and logged as a default."""
    chains: dict[str, list[str]] = {}
    for ln in prot_h.read_text().splitlines():
        if ln.startswith("ATOM"):
            chains.setdefault(ln[21], []).append(ln)
    out_lines, serial = [], 1
    for ch, lines in chains.items():
        by_res: dict[int, list[str]] = {}
        for ln in lines:
            by_res.setdefault(int(ln[22:26]), []).append(ln)
        resids = sorted(by_res)

        def atom(rid, name):
            for ln in by_res[rid]:
                if ln[12:16].strip() == name:
                    return np.array([float(ln[30:38]), float(ln[38:46]), float(ln[46:54])])
            raise KeyError((ch, rid, name))

        frags, cur = [], [resids[0]]
        for a, b in zip(resids, resids[1:]):
            if np.linalg.norm(atom(b, "N") - atom(a, "C")) > 2.0:
                if decision_at(audit, "chain_gap", ch, a, b) != "cap":
                    log.decision("chain_gap", "default_cap", {"chain": ch, "gap_length": b - a - 1})
                frags.append(cur)
                cur = [b]
            else:
                cur.append(b)
        frags.append(cur)
        trunc_n, trunc_c = truncated.get(ch, (False, False))
        for i, fr in enumerate(frags):
            cap_n = trunc_n if i == 0 else True
            cap_c = trunc_c if i == len(frags) - 1 else True
            first, last = fr[0], fr[-1]
            if cap_n:
                N, CA, C = (atom(first, x) for x in ("N", "CA", "C"))
                cc = _place(C, CA, N, 1.335, 121.7, -120.0)
                out_lines.append(
                    _fmt(serial, "CH3", "ACE", ch, first - 1, _place(CA, N, cc, 1.521, 116.2, 180.0), "C")
                )
                serial += 1
                out_lines.append(_fmt(serial, "C", "ACE", ch, first - 1, cc, "C"))
                serial += 1
                out_lines.append(
                    _fmt(serial, "O", "ACE", ch, first - 1, _place(CA, N, cc, 1.229, 122.5, 0.0), "O")
                )
                serial += 1
            for rid in fr:
                for ln in by_res[rid]:
                    nm = ln[12:16].strip()
                    if cap_n and rid == first and nm in ("H1", "H2", "H3", "H"):
                        continue
                    if cap_c and rid == last and nm == "OXT":
                        continue
                    out_lines.append(ln[:6] + f"{serial:5d}" + ln[11:])
                    serial += 1
            if cap_c:
                N2, CA2, C2 = (atom(last, x) for x in ("N", "CA", "C"))
                nn = _place(N2, CA2, C2, 1.335, 116.2, 140.0)
                out_lines.append(_fmt(serial, "N", "NME", ch, last + 1, nn, "N"))
                serial += 1
                out_lines.append(
                    _fmt(serial, "C", "NME", ch, last + 1, _place(CA2, C2, nn, 1.449, 121.9, 180.0), "C")
                )
                serial += 1
            out_lines.append("TER")
        n_break = len(frags) - 1
        items = [
            ("Residues", len(resids)),
            ("Internal breaks", n_break),
            ("N-terminus", "ACE cap" if trunc_n else "native, charged"),
            ("C-terminus", "NME cap" if trunc_c else "native, charged"),
        ]
        if n_break:
            items += [("Break caps", "NME / ACE"), ("Missing residues", "not modeled")]
            log.warn("Protein", f"Chain {ch}", items)
        else:
            log.add("Protein", f"Chain {ch}", items)
    out.write_text("\n".join(out_lines) + "\nEND\n")
    write_residue_map(out, out.with_name("residue_map.json"))


def write_residue_map(capped: Path, dest: Path) -> None:
    """Residue order in the simulation -> [chain, PDB residue number, residue name], so reports can use the PDB's own numbering.
    Caps (ACE/NME) are recorded with number null."""
    import json

    order, last = [], None
    for ln in capped.read_text().splitlines():
        if not ln.startswith("ATOM"):
            continue
        key = (ln[21], int(ln[22:26]), ln[17:20].strip())
        if key != last:
            order.append([key[0], None if key[2] in ("ACE", "NME") else key[1], key[2]])
            last = key
    dest.write_text(json.dumps(order))
