"""Export a light trajectory for the in-browser 3D viewer: protein + ligand heavy atoms (no water), made whole, fitted onto the
starting structure, written as a multi-model PDB with the PDB's own residue numbers and chain letters. Frame 0 is the starting pose."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .report import _kabsch, _whole

MAX_LINES = 140_000  # atoms x frames; keeps the file around 10 MB


def export(run: Path, out: Path, max_frames: int = 25) -> dict:
    import MDAnalysis as mda

    out.mkdir(exist_ok=True)
    for f in ("prod.tpr", "prod.xtc", "em.gro"):
        if not (run / f).exists():
            raise FileNotFoundError(f"{f} is missing: the run has not produced it yet.")
    u = mda.Universe(str(run / "prod.tpr"), str(run / "prod.xtc"))
    ref = mda.Universe(str(run / "prod.tpr"), str(run / "em.gro"))
    maps = run / "residue_map.json"
    order = json.loads(maps.read_text()) if maps.exists() else None
    for univ in (u, ref):
        prot = univ.select_atoms("protein")
        if order and len(order) == len(prot.residues):
            chains = np.array(["L"] * len(univ.atoms), dtype=object)
            resids = prot.residues.resids.copy()
            for r, o in zip(prot.residues, order):
                chains[r.atoms.indices] = o[0]
            resids = [o[1] if o[1] is not None else 0 for o in order]
            univ.add_TopologyAttr("chainIDs", chains)
            prot.residues.resids = resids
        else:
            univ.add_TopologyAttr("chainIDs", np.array(["A"] * len(univ.atoms), dtype=object))
    show, rshow = (x.select_atoms("(protein or resname LIG) and not name H*") for x in (u, ref))
    prot, rprot = u.select_atoms("protein"), ref.select_atoms("protein")
    ligs, rligs = list(u.select_atoms("resname LIG").residues), list(ref.select_atoms("resname LIG").residues)
    n = len(u.trajectory)
    k = max(5, min(max_frames, MAX_LINES // max(len(show), 1)))
    frames = sorted(set(np.linspace(0, n - 1, k).astype(int)))
    _whole(rprot, rligs, ref.dimensions[:3])
    rca, ca = rprot.select_atoms("name CA"), prot.select_atoms("name CA")
    rca_xyz = rca.positions.copy()
    times = [0.0]
    with mda.Writer(str(out / "traj.pdb"), len(show), multiframe=True) as W:
        W.write(rshow)  # frame 0: the starting structure
        for fi in frames:
            ts = u.trajectory[fi]
            _whole(prot, ligs, ts.dimensions[:3])
            R, pc, qc = _kabsch(ca.positions, rca_xyz)
            show.positions = (show.positions - pc) @ R.T + qc
            W.write(show)
            times.append(round(ts.time / 1000, 3))
    info = dict(frames=len(times), times_ns=times, atoms=len(show))
    (out / "traj.json").write_text(json.dumps(info))
    return info
