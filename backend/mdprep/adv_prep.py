"""Advanced structure edits: point mutations, per-residue protonation states, disulfide bonds, kept crystal waters and ions.

All of these work on PDB text lines (fixed columns) produced by the standard pipeline; nothing here calls a program. A request
that names a residue that is not there, or a state the residue cannot take, raises `AdvError` with a message that says which
one, so a typo never silently does nothing. Every applied change is written to the change log as a warning-level entry."""

from __future__ import annotations

import math
import random
from pathlib import Path

import numpy as np

from . import advanced as adv
from .changelog import ChangeLog

SIDECHAIN_KEEP = {"N", "CA", "C", "O", "OXT", "CB", "H", "H1", "H2", "H3", "HA", "HA2", "HA3"}
# Titratable hydrogens: removed from an overridden residue so tleap rebuilds the right ones from the new state's template.
TITRATABLE_H = {
    "HIS": {"HD1", "HE2"}, "HID": {"HD1", "HE2"}, "HIE": {"HD1", "HE2"}, "HIP": {"HD1", "HE2"},
    "ASP": {"HD2"}, "ASH": {"HD2"}, "GLU": {"HE2"}, "GLH": {"HE2"},
    "LYS": {"HZ1", "HZ2", "HZ3"}, "LYN": {"HZ1", "HZ2", "HZ3"},
    "CYS": {"HG"}, "CYM": {"HG"}, "CYX": {"HG"},
}  # fmt: skip
ION_AMBER = {"ZN": "Zn2+", "MG": "Mg2+", "CA": "Ca2+", "MN": "Mn2+", "NA": "Na+", "K": "K+", "CL": "Cl-"}
SS_MAX_A = 2.5  # SG-SG distance that counts as a disulfide when detecting
SS_EXPLICIT_MAX_A = 3.2  # the farthest an explicitly requested pair may be


class AdvError(ValueError):
    """The request cannot be applied to this structure; the message names what and why."""


def _is_atom(ln: str) -> bool:
    return ln.startswith(("ATOM", "HETATM"))


def _key(ln: str) -> tuple[str, int]:
    return ln[21], int(ln[22:26])


def _name(ln: str) -> str:
    return ln[12:16].strip()


def _res(ln: str) -> str:
    return ln[17:20].strip()


def _xyz(ln: str) -> np.ndarray:
    return np.array([float(ln[30:38]), float(ln[38:46]), float(ln[46:54])])


def _is_h(name: str) -> bool:
    n = name.lstrip("0123456789")
    return n.startswith("H")


def _renumber(lines: list[str]) -> list[str]:
    out, s = [], 0
    for ln in lines:
        if _is_atom(ln):
            s += 1
            out.append(ln[:6] + f"{s:5d}" + ln[11:])
        else:
            out.append(ln)
    return out


def _index(lines: list[str]) -> dict[tuple[str, int], list[int]]:
    idx: dict[tuple[str, int], list[int]] = {}
    for i, ln in enumerate(lines):
        if _is_atom(ln):
            idx.setdefault(_key(ln), []).append(i)
    return idx


def _need(idx, chain: str, resnum: int, what: str) -> list[int]:
    if (chain, resnum) not in idx:
        raise AdvError(f"{what}: residue {chain}{resnum} is not in the selected chains")
    return idx[(chain, resnum)]


# -------------------------------------------------------------------------------------------------------- mutations
def apply_mutations(pdb_in: Path, pdb_out: Path, mutations: list[adv.Mutation], log: ChangeLog) -> None:
    """Rename each residue and cut its side chain back to CB (to the backbone for GLY). PDB2PQR then rebuilds the missing
    heavy atoms of the new residue; the restrained minimization settles them. The structure is modelled there, not measured."""
    lines = pdb_in.read_text().splitlines()
    if not mutations:
        pdb_out.write_text("\n".join(lines) + "\n")
        return
    idx = _index(lines)
    drop: set[int] = set()
    rows = []
    for m in mutations:
        ids = _need(idx, m.chain, m.resnum, "mutation")
        old = _res(lines[ids[0]])
        if old in {"GLY", "PRO"} and m.to == old:
            raise AdvError(f"mutation {m.chain}{m.resnum}: {old} is already {m.to}")
        if old == m.to:
            raise AdvError(f"mutation {m.chain}{m.resnum}: the residue is already {m.to}")
        if old not in adv.MUTATION_TARGETS and old not in {"PRO", "CYS", "MSE"}:
            raise AdvError(f"mutation {m.chain}{m.resnum}: {old} is not a standard residue")
        for i in ids:
            n = _name(lines[i])
            keep = n in SIDECHAIN_KEEP and not (m.to == "GLY" and n == "CB") and not _is_h(n)
            if keep:
                lines[i] = lines[i][:17] + f"{m.to:>3}" + lines[i][20:]
            else:
                drop.add(i)
        rows.append((f"{m.chain}{m.resnum}", f"{old} to {m.to}"))
    out = _renumber([ln for i, ln in enumerate(lines) if i not in drop])
    pdb_out.write_text("\n".join(out) + "\n")
    log.warn(
        "Protein",
        "Point mutations (modelled)",
        [(k, v) for k, v in rows]
        + [("Method", "side chain cut to CB, rebuilt by PDB2PQR, settled by restrained minimization"), ("Reliability", "the new side chain is a model, not an experimental structure")],
    )


# ----------------------------------------------------------------------------------------------------- protonation
def apply_protonation(pdb_in: Path, pdb_out: Path, overrides: list[adv.Protonation], log: ChangeLog) -> None:
    """Set the Amber state of chosen residues on the protonated protein: rename and drop the titratable hydrogens so tleap
    rebuilds them from the new state's template."""
    lines = pdb_in.read_text().splitlines()
    if not overrides:
        pdb_out.write_text("\n".join(lines) + "\n")
        return
    idx = _index(lines)
    drop: set[int] = set()
    rows = []
    for o in overrides:
        ids = _need(idx, o.chain, o.resnum, "protonation")
        old = _res(lines[ids[0]])
        legal = adv.LEGAL_STATES.get(old)
        if legal is None:
            raise AdvError(f"protonation {o.chain}{o.resnum}: {old} has no alternative states")
        if o.state not in legal:
            raise AdvError(f"protonation {o.chain}{o.resnum}: {old} can be {', '.join(sorted(legal))}, not {o.state}")
        if o.state == old:
            continue
        if old == "CYX" or o.state == "CYX":
            raise AdvError(f"protonation {o.chain}{o.resnum}: use the disulfide setting to make or break a disulfide bond")
        for i in ids:
            n = _name(lines[i])
            if n in TITRATABLE_H.get(old, set()):
                drop.add(i)
            else:
                lines[i] = lines[i][:17] + f"{o.state:>3}" + lines[i][20:]
        rows.append((f"{o.chain}{o.resnum}", f"{old} to {o.state}"))
    out = _renumber([ln for i, ln in enumerate(lines) if i not in drop])
    pdb_out.write_text("\n".join(out) + "\n")
    if rows:
        log.warn("Protein", "Protonation overrides", rows + [("Hydrogens", "rebuilt by tleap from the new state's template")])


# ----------------------------------------------------------------------------------------------------- disulfides
def plan_disulfides(
    pdb_in: Path, pdb_out: Path, ds: adv.Disulfides, log: ChangeLog
) -> tuple[list, list]:
    """Decide the disulfide bonds and name the cysteines to match: bonded ones CYX, the others CYS. Returns the bonded pairs
    as ((chain, resnum), (chain, resnum)). Also returns the pairs whose sulfur atoms are too far apart for tleap to bond on its
    own; the build writes a `bond` command for those."""
    lines = pdb_in.read_text().splitlines()
    idx = _index(lines)
    sg = {}
    for k, ids in idx.items():
        if _res(lines[ids[0]]) in {"CYS", "CYX", "CYM"}:
            for i in ids:
                if _name(lines[i]) == "SG":
                    sg[k] = _xyz(lines[i])
    pairs: list[tuple[tuple[str, int], tuple[str, int]]] = []
    if ds.mode == "auto":
        keys = sorted(sg)
        taken: set = set()
        for a in range(len(keys)):
            for b in range(a + 1, len(keys)):
                ka, kb = keys[a], keys[b]
                if ka in taken or kb in taken:
                    continue
                if np.linalg.norm(sg[ka] - sg[kb]) <= SS_MAX_A:
                    pairs.append((ka, kb))
                    taken |= {ka, kb}
    elif ds.mode == "explicit":
        seen: set = set()
        for pr in ds.pairs:
            ka, kb = (pr[0].chain, pr[0].resnum), (pr[1].chain, pr[1].resnum)
            for k in (ka, kb):
                if k not in sg:
                    raise AdvError(f"disulfide: {k[0]}{k[1]} is not a cysteine in the selected chains")
                if k in seen:
                    raise AdvError(f"disulfide: {k[0]}{k[1]} is in more than one pair")
                seen.add(k)
            if ka == kb:
                raise AdvError(f"disulfide: {ka[0]}{ka[1]} cannot bond to itself")
            d = float(np.linalg.norm(sg[ka] - sg[kb]))
            if d > SS_EXPLICIT_MAX_A:
                raise AdvError(f"disulfide {ka[0]}{ka[1]}-{kb[0]}{kb[1]}: the sulfur atoms are {d:.1f} A apart (limit {SS_EXPLICIT_MAX_A} A)")
            pairs.append((ka, kb))
    bonded = {k for pr in pairs for k in pr}
    drop: set[int] = set()
    changed = []
    for k, ids in idx.items():
        old = _res(lines[ids[0]])
        if old not in {"CYS", "CYX", "CYM"}:
            continue
        new = "CYX" if k in bonded else ("CYM" if old == "CYM" else "CYS")
        if new == old:
            continue
        for i in ids:
            n = _name(lines[i])
            if n == "HG" and new == "CYX":
                drop.add(i)
            else:
                lines[i] = lines[i][:17] + f"{new:>3}" + lines[i][20:]
        changed.append((f"{k[0]}{k[1]}", f"{old} to {new}"))
    pdb_out.write_text("\n".join(_renumber([ln for i, ln in enumerate(lines) if i not in drop])) + "\n")
    items = [("Mode", ds.mode), ("Bonds", ", ".join(f"{a[0]}{a[1]}-{b[0]}{b[1]}" for a, b in pairs) or "none")]
    if ds.mode == "auto" or not changed:
        log.add("Protein", "Disulfide bonds", items + ([("Renamed", ", ".join(f"{a} {b}" for a, b in changed))] if changed else []))
    else:
        log.warn("Protein", "Disulfide bonds (user set)", items + [("Renamed", ", ".join(f"{a} {b}" for a, b in changed))])
    far = [(a, b) for a, b in pairs if float(np.linalg.norm(sg[a] - sg[b])) > SS_MAX_A]
    return pairs, far


def bond_commands(pairs, residue_map: list[list]) -> list[str]:
    """tleap `bond` lines. tleap numbers residues in file order (caps included), so translate from PDB numbering with the
    residue map the capping step wrote ([chain, number|null, name] per residue)."""
    pos = {(c, n): i + 1 for i, (c, n, _r) in enumerate(residue_map) if n is not None}
    out = []
    for a, b in pairs:
        if a not in pos or b not in pos:
            raise AdvError(f"disulfide {a[0]}{a[1]}-{b[0]}{b[1]}: residue lost while building the system")
        out.append(f"bond SYS.{pos[a]}.SG SYS.{pos[b]}.SG")
    return out


# ------------------------------------------------------------------------------------------------- waters and ions
def _tip3p(o: np.ndarray, seed: int) -> list[np.ndarray]:
    """H positions for a TIP3P water at O (0.9572 A, 104.52 degrees), orientation drawn from `seed` (minimization relaxes it)."""
    rng = random.Random(seed)
    u = np.array([rng.gauss(0, 1) for _ in range(3)])
    u /= np.linalg.norm(u)
    t = np.cross(u, [1.0, 0.0, 0.0] if abs(u[0]) < 0.9 else [0.0, 1.0, 0.0])
    t /= np.linalg.norm(t)
    half = math.radians(104.52 / 2)
    return [o + 0.9572 * (math.cos(half) * u + sgn * math.sin(half) * t) for sgn in (1, -1)]


def extras(st, ligand_sites, spec: adv.AdvancedSpec, chains: list[str] | None, out: Path, log: ChangeLog) -> int:
    """Write the crystal waters and ions to keep (Amber names, TIP3P hydrogens placed) to `out`. Returns how many residues."""
    import gemmi

    lig_atoms: list[np.ndarray] = []
    for site in ligand_sites:
        for ch in st[0]:
            for r in ch:
                if ch.name == site.chain and r.het_flag == "H" and r.name == site.resname and r.seqid.num == site.seqid:
                    lig_atoms += [np.array([a.pos.x, a.pos.y, a.pos.z]) for a in r if a.element != gemmi.Element("H")]
    if spec.water.mode == "near_ligand" and not lig_atoms:
        raise AdvError("water: 'near_ligand' needs a simulated ligand")
    want_ions = set(spec.ions)
    lines: list[str] = []
    nw = 0
    ni: dict[str, int] = {}
    serial = 0
    for ch in st[0]:
        if chains and ch.name not in chains:
            continue
        for r in ch:
            if r.het_flag != "H":
                continue
            if r.name in {"HOH", "WAT", "DOD"} and spec.water.mode != "none":
                for a in r:
                    if a.name.strip() != "O":
                        continue
                    o = np.array([a.pos.x, a.pos.y, a.pos.z])
                    if spec.water.mode == "near_ligand" and min(np.linalg.norm(o - x) for x in lig_atoms) > spec.water.radius_A:
                        continue
                    nw += 1
                    hs = _tip3p(o, 1000 + nw)
                    for nm, el, p in (("O", "O", o), ("H1", "H", hs[0]), ("H2", "H", hs[1])):
                        serial += 1
                        lines.append(_pdb_line(serial, nm, "WAT", "W", nw, p, el))
            elif r.name in want_ions and r.name in ion_names():
                a = r[0]
                nm = ION_AMBER[r.name]
                ni[r.name] = ni.get(r.name, 0) + 1
                serial += 1
                lines.append(_pdb_line(serial, nm, nm, "Z", sum(ni.values()), np.array([a.pos.x, a.pos.y, a.pos.z]), nm[:1]))
    if want_ions - {k for k in ni}:
        missing = sorted(want_ions - set(ni))
        raise AdvError(f"ions: {', '.join(missing)} not found in the selected chains of this structure")
    if lines:
        out.write_text("\n".join(lines) + "\nEND\n")
    items = [("Crystal waters kept", f"{nw} ({spec.water.mode}" + (f", {spec.water.radius_A:g} A of the ligand)" if spec.water.mode == "near_ligand" else ")"))]
    items += [("Ions kept", ", ".join(f"{k} x{v}" for k, v in sorted(ni.items())) or "none")]
    items += [("Hydrogens", "TIP3P geometry, orientation relaxed by minimization")]
    if nw or ni:
        log.warn("System", "Kept crystal waters and ions", items + [("Metal sites", "ions are plain charged spheres here; no bonded model for coordinating residues")] if ni else items)
    return nw + sum(ni.values())


def ion_names() -> set[str]:
    return set(ION_AMBER)


def _pdb_line(serial: int, name: str, res: str, chain: str, resnum: int, xyz, el: str) -> str:
    nm = f"{name:<4}" if len(name) >= 3 else f" {name:<3}"
    return f"HETATM{serial:5d} {nm}{res:>4} {chain}{resnum:4d}    {xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}  1.00  0.00          {el:>2}"


# ----------------------------------------------------------------------------------------------------- termini
def termini_overrides(spec: adv.AdvancedSpec, truncated: dict[str, tuple[bool, bool]], log: ChangeLog) -> dict[str, tuple[bool, bool]]:
    """Per chain (cap N, cap C): 'cap' always caps, 'charged' never caps, 'auto' keeps the standard decision."""
    out = dict(truncated)
    rows = []
    for t in spec.termini:
        if t.chain not in truncated:
            raise AdvError(f"termini: chain {t.chain} is not in the structure")
        n, c = truncated[t.chain]
        nn = {"auto": n, "cap": True, "charged": False}[t.n]
        cc = {"auto": c, "cap": True, "charged": False}[t.c]
        out[t.chain] = (nn, cc)
        if (nn, cc) != (n, c):
            rows.append((f"Chain {t.chain}", f"N-terminus {'ACE cap' if nn else 'charged'}, C-terminus {'NME cap' if cc else 'charged'}"))
    if rows:
        log.warn("Protein", "Terminus overrides", rows)
    return out
