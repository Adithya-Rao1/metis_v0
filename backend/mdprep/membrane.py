"""Membrane mode: orient the protein with MEMEMBED, size and cache a POPC bilayer, insert the protein by deleting overlapping
lipids and waters, and assemble the Amber system. Same recipe as the hand-built UT-A2 system (Lipid21 + ff14SB + TIP3P)."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from . import build
from .changelog import ChangeLog

LIPIDS = ("PC", "PA", "OL")  # the three Lipid21 residues that make one POPC
SOLV = ("WAT", "K+", "Cl-")
LIP_CUT, WAT_CUT = (
    1.6,
    2.2,
)  # delete a lipid / water when any atom is closer than this (A) to the protein or ligands
XY_MARGIN = 20.0  # A of lipid between the protein and its own periodic image on each side
HEAD_Z = 20.0  # A, approximate distance of POPC head groups from the bilayer centre


def _xyz(line):
    return np.array([float(line[30:38]), float(line[38:46]), float(line[46:54])])


def _atoms(path):
    return [l for l in Path(path).read_text().splitlines() if l.startswith(("ATOM", "HETATM"))]


def _kabsch(P, Q):
    pc, qc = P.mean(0), Q.mean(0)
    U, _, Vt = np.linalg.svd((P - pc).T @ (Q - qc))
    R = Vt.T @ np.diag([1, 1, np.sign(np.linalg.det(Vt.T @ U.T))]) @ U.T
    return R, pc, qc


def _move(path: Path, f) -> None:
    out = []
    for l in path.read_text().splitlines():
        if l.startswith(("ATOM", "HETATM")):
            x = f(_xyz(l))
            l = l[:30] + f"{x[0]:8.3f}{x[1]:8.3f}{x[2]:8.3f}" + l[54:]
        out.append(l)
    path.write_text("\n".join(out) + "\n")


def orient(work: Path, log: ChangeLog) -> dict:
    """Run MEMEMBED on the protein, then apply the same rigid motion to the capped protein and the ligands so the membrane
    normal is z and the membrane centre is z = 0."""
    exe = shutil.which("memembed")
    if exe is None:
        raise RuntimeError(
            "memembed is not installed (it ships with packmol-memgen); it is required to orient membrane proteins."
        )
    raw, emb = work / "protein_raw.pdb", work / "memembed.pdb"
    r = subprocess.run([exe, "-o", str(emb), str(raw)], capture_output=True, text=True, cwd=work)
    (work / "memembed.log").write_text(r.stdout + r.stderr)
    if not emb.exists():
        raise RuntimeError(
            "MEMEMBED failed to orient the protein (see memembed.log). Is it really a membrane protein?"
        )
    ca = lambda ls: np.array([_xyz(l) for l in ls if l[12:16].strip() == "CA"])
    P, Q = ca(_atoms(raw)), ca([l for l in _atoms(emb) if l.startswith("ATOM")])
    if len(P) != len(Q) or len(P) < 10:
        raise RuntimeError(f"MEMEMBED output does not match the input ({len(P)} vs {len(Q)} CA atoms).")
    R, pc, qc = _kabsch(P, Q)
    rms = float(np.sqrt((((P - pc) @ R.T + qc - Q) ** 2).sum(1).mean()))
    if rms > 0.3:
        raise RuntimeError(
            f"Could not map the MEMEMBED orientation back onto the prepared protein (RMS {rms:.2f} A)."
        )
    f = lambda x: (x - pc) @ R.T + qc
    shutil.copy(work / "protein_capped.pdb", work / "protein_capped_unoriented.pdb")
    for name in ("protein_capped.pdb", "ligands.pdb"):
        if (work / name).exists():
            _move(work / name, f)
    xyz = np.array(
        [_xyz(l) for l in _atoms(work / "protein_capped.pdb") if not l[12:16].strip().startswith("H")]
    )
    energy = next((l.split()[-1] for l in emb.read_text().splitlines() if "MEMBRANE_ENERGY" in l), "?")
    inside = int(
        (
            np.abs(
                np.array(
                    [_xyz(l)[2] for l in _atoms(work / "protein_capped.pdb") if l[12:16].strip() == "CA"]
                )
            )
            < 15
        ).sum()
    )
    info = dict(
        xy=(float(np.ptp(xyz[:, 0])), float(np.ptp(xyz[:, 1]))),
        zmax=float(np.abs(xyz[:, 2]).max()),
        inside=inside,
    )
    log.add(
        "Membrane",
        "Orientation (MEMEMBED)",
        [
            ("Energy", energy),
            ("Protein z-span", f"{xyz[:, 2].min():.0f} to {xyz[:, 2].max():.0f} \u00c5"),
            ("Residues within 15 \u00c5 of membrane centre", inside),
            ("Transformation", "protein and ligands rotated, membrane normal along z"),
        ],
    )
    if inside < 60:
        log.warn(
            "Membrane",
            "Membrane core coverage",
            [
                ("Residues in membrane core", inside),
                ("Possible causes", "protein not membrane-spanning; MEMEMBED misplacement"),
                ("Verification", "3D view before running"),
            ],
        )
    log.warn(
        "Membrane",
        "Sidedness",
        [
            ("Extracellular and cytoplasmic labels", "not assigned"),
            ("Limitation", "MEMEMBED fixes the membrane axis, not the side"),
            ("Verification", "3D view"),
        ],
    )
    return info


def bilayer_spec(info: dict) -> tuple[int, int]:
    L = int(math.ceil((max(info["xy"]) + 2 * XY_MARGIN) / 10.0) * 10)
    L = max(L, 80)
    overhang = max(0.0, info["zmax"] - HEAD_Z)
    W = max(24, int(math.ceil((overhang + 12) / 4.0) * 4))
    if L > 200:
        raise RuntimeError(
            f"The protein is too wide for this prototype (needs a {L} A bilayer; limit 200 A)."
        )
    return L, W


def get_bilayer(L: int, W: int, cache: Path, log: ChangeLog) -> Path:
    d = cache / f"POPC_L{L}_W{W}"
    f = d / "bilayer.pdb"
    if f.exists():
        log.add(
            "Membrane",
            "Bilayer",
            [
                ("Lipid", "POPC"),
                ("Size", f"{L} \u00d7 {L} \u00c5"),
                ("Water layers", f"{W} \u00c5"),
                ("Source", "bilayer cache"),
            ],
        )
        return f
    exe = shutil.which("packmol-memgen")
    if exe is None:
        raise RuntimeError("packmol-memgen is not installed; it is required to build the bilayer.")
    d.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("AMBERHOME", str(Path(shutil.which("tleap")).resolve().parent.parent))
    r = subprocess.run(
        [
            exe,
            "-l",
            "POPC",
            "-r",
            "1",
            "--distxy_fix",
            str(L),
            "--dist_wat",
            str(W),
            "--salt",
            "--saltcon",
            "0.15",
            "--nloop",
            "40",
            "--nloop_all",
            "150",
            "-o",
            "bilayer.pdb",
        ],
        cwd=d,
        env=env,
        capture_output=True,
        text=True,
    )
    (d / "packmol-memgen.log").write_text(r.stdout + r.stderr)
    if not f.exists():
        raise RuntimeError(f"packmol-memgen did not produce a bilayer (see {d / 'packmol-memgen.log'}).")
    log.add(
        "Membrane",
        "Bilayer",
        [
            ("Lipid", "POPC"),
            ("Size", f"{L} \u00d7 {L} \u00c5"),
            ("Water layers", f"{W} \u00c5"),
            ("Salt", "0.15 M KCl"),
            ("Source", "built with packmol-memgen, cached for reuse"),
        ],
    )
    return f


def _residues(lines):
    cur, key = None, None
    for ln in lines:
        k = (ln[17:20].strip(), ln[21], ln[22:27])
        if k != key:
            if cur is not None:
                yield cur
            cur, key = (k[0], []), k
        cur[1].append(ln)
    if cur is not None:
        yield cur


def insert(work: Path, bilayer_pdb: Path, log: ChangeLog) -> None:
    """Centre the oriented solute on the bilayer, delete lipids and waters that overlap it, write system_raw.pdb."""
    prot = [
        l for l in (work / "protein_capped.pdb").read_text().splitlines() if l.startswith(("ATOM", "TER"))
    ]
    lig = (
        [
            l
            for l in (work / "ligands.pdb").read_text().splitlines()
            if l.startswith(("HETATM", "ATOM", "TER"))
        ]
        if (work / "ligands.pdb").exists()
        else []
    )
    solute = prot + lig
    P = np.array([_xyz(l) for l in solute if l.startswith(("ATOM", "HETATM"))])
    bil = list(_residues(_atoms(bilayer_pdb)))
    lipid_xyz = np.array([_xyz(l) for rn, ls in bil if rn in LIPIDS for l in ls])
    cen = np.array(
        [
            (lipid_xyz[:, 0].max() + lipid_xyz[:, 0].min()) / 2,
            (lipid_xyz[:, 1].max() + lipid_xyz[:, 1].min()) / 2,
            lipid_xyz[:, 2].mean(),
        ]
    )
    shift = np.array(
        [cen[0] - P[:, 0].mean(), cen[1] - P[:, 1].mean(), cen[2]]
    )  # protein centred in xy; z = 0 is the membrane centre
    moved = []
    for l in solute:
        if l.startswith(("ATOM", "HETATM")):
            x = _xyz(l) + shift
            l = l[:30] + f"{x[0]:8.3f}{x[1]:8.3f}{x[2]:8.3f}" + l[54:]
        moved.append(l)
    tree = cKDTree(P + shift)
    mols, i = [], 0
    while i < len(bil):
        rn, ls = bil[i]
        if rn in LIPIDS:
            trip = bil[i : i + 3]
            if len(trip) != 3 or len({r for r, _ in trip}) != 3 or any(r not in LIPIDS for r, _ in trip):
                raise RuntimeError(f"Unexpected lipid layout in the bilayer file near residue {i}.")
            mols.append(("POPC", [l for _, t in trip for l in t]))
            i += 3
        else:
            mols.append((rn, ls))
            i += 1
    kept, removed = [], Counter()
    for rn, ls in mols:
        d, _ = tree.query(np.array([_xyz(l) for l in ls]), k=1)
        if d.min() < (LIP_CUT if rn == "POPC" else WAT_CUT):
            removed[rn] += 1
        else:
            kept.append((rn, ls))
    out = list(moved) + ["TER"]
    for rn, ls in kept:
        out.extend(ls)
        if rn == "POPC":
            out.append("TER")  # keeps neighbouring lipids unbonded
    out.append("END")
    (work / "system_raw.pdb").write_text("\n".join(out) + "\n")
    n_pc = sum(1 for rn, _ in kept if rn == "POPC")
    log.add(
        "Membrane",
        "Lipid insertion",
        [
            ("Lipids removed", f"{removed['POPC']} POPC"),
            ("Waters removed", removed["WAT"]),
            ("Lipids kept", f"{n_pc} POPC"),
            ("Waters kept", sum(1 for r, _ in kept if r == "WAT")),
        ],
    )
    log.warn(
        "Membrane",
        "Overlap-based lipid removal",
        [
            ("Rule", "lipids deleted only where atoms overlap"),
            ("Risk", "a lipid can remain in a hollow interior or channel"),
            ("Verification", "3D view of the starting structure"),
        ],
    )


def assemble(work: Path, has_ligand: bool, log: ChangeLog) -> None:
    head = "source leaprc.lipid21\n" + (
        build.HEADER.format(lig="lig") if has_ligand else build.HEADER.split("loadamberparams")[0]
    )
    load = "SYS = loadpdb system_raw.pdb\n"
    out = build.tleap(head + load + "charge SYS\nquit\n", work, "leap_probe")
    q = build.unit_charge(out)
    ions = ""
    if round(q) < 0:
        ions = f"addionsrand SYS K+ {-round(q)}\n"
    elif round(q) > 0:
        ions = f"addionsrand SYS Cl- {round(q)}\n"
    out2 = build.tleap(
        head
        + load
        + ions
        + "charge SYS\nsetBox SYS vdw\nsaveamberparm SYS sys.prmtop sys.inpcrd\nsavepdb SYS sys.pdb\nquit\n",
        work,
        "leap_final",
    )
    log.add(
        "System",
        "Membrane solvation and ions",
        [
            ("Net charge before ions", f"{q:+.4f}"),
            ("Neutralizing ions", f"{abs(round(q))} {'K+' if q < 0 else 'Cl-'}, replacing waters"),
            ("Final net charge", f"{build.unit_charge(out2):+.4f}"),
        ],
    )
