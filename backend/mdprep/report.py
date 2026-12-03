"""Results report for a finished protein-ligand run: is the ligand still where it started, which contacts persist, is the
protein stable. Plain analysis code and fixed rules: the verdict sentences are templates filled with measured numbers,
and every claim in them comes from the trajectory. Needs MDAnalysis and matplotlib."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

CONTACT_CUT = 4.0  # A, heavy atom to heavy atom
HBOND_CUT = 3.5  # A, N/O to N/O distance only (no angle criterion)
POCKET_CUT = 8.0  # A, CA atoms within this of the starting ligand define the fitting pocket
OI = ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00", "#56B4E9"]


def _kabsch(P, Q):
    pc, qc = P.mean(0), Q.mean(0)
    U, _, Vt = np.linalg.svd((P - pc).T @ (Q - qc))
    d = np.sign(np.linalg.det(Vt.T @ U.T))
    return Vt.T @ np.diag([1, 1, d]) @ U.T, pc, qc


def _whole(prot, ligs, box):
    """Make the protein and each ligand copy whole and put each ligand next to the protein (orthorhombic box)."""
    prot.unwrap(compound="fragments")
    c = prot.center_of_mass()
    for r in ligs:
        r.atoms.unwrap(compound="fragments")
        r.atoms.translate(-np.round((r.atoms.center_of_mass() - c) / box) * box)


def _voronoi_areas(xy: np.ndarray, box_xy: np.ndarray) -> np.ndarray:
    """Area of each point's Voronoi cell in a periodic rectangle (points are lipid phosphorus atoms of one leaflet)."""
    from scipy.spatial import Voronoi

    xy = xy % box_xy
    shifts = np.array([(i, j) for i in (-1, 0, 1) for j in (-1, 0, 1)])
    pts = np.concatenate([xy + sh * box_xy for sh in shifts])
    vor = Voronoi(pts)
    centre = int(np.where((shifts == 0).all(1))[0][0])
    areas = np.zeros(len(xy))
    for k in range(len(xy)):
        region = vor.regions[vor.point_region[centre * len(xy) + k]]
        if -1 in region or not region:
            areas[k] = np.nan
            continue
        v = vor.vertices[region]
        areas[k] = 0.5 * abs(np.dot(v[:, 0], np.roll(v[:, 1], 1)) - np.dot(v[:, 1], np.roll(v[:, 0], 1)))
    return areas


def _labels(run: Path, prot) -> dict:
    """resindex -> label. Uses residue_map.json (PDB numbering) when it matches the system; otherwise the simulation's own numbering."""
    f = run / "residue_map.json"
    if f.exists():
        order = json.loads(f.read_text())
        if len(order) == len(prot.residues):
            multi = len({o[0] for o in order}) > 1
            return {
                r.resindex: f"{o[2].title()}{o[1] if o[1] is not None else ''}{'' if o[1] is None or not multi else ':' + o[0]}"
                for r, o in zip(prot.residues, order)
            }
    return {r.resindex: f"{r.resname.title()}{r.resid}" for r in prot.residues}


def analyze(run: Path, out: Path, max_frames: int = 600) -> dict:
    import MDAnalysis as mda
    from MDAnalysis.lib.distances import capped_distance

    out.mkdir(exist_ok=True)
    tpr, xtc, start = run / "prod.tpr", run / "prod.xtc", run / "em.gro"
    for f in (tpr, xtc, start):
        if not f.exists():
            raise FileNotFoundError(f"{f.name} is missing: the run has not produced it yet.")
    u = mda.Universe(str(tpr), str(xtc))
    ref = mda.Universe(str(tpr), str(start))  # minimized system built from the deposited pose
    prot, rprot = u.select_atoms("protein"), ref.select_atoms("protein")
    ligs = list(u.select_atoms("resname LIG").residues)
    rligs = list(ref.select_atoms("resname LIG").residues)
    n_total = len(u.trajectory)
    stride = max(1, n_total // max_frames)
    frames = list(range(0, n_total, stride))
    nf = len(frames)
    heavy = lambda r: r.atoms[[not n.startswith("H") for n in r.atoms.names]]
    lig_h = [heavy(r) for r in ligs]
    rlig_h = [heavy(r) for r in rligs]
    polar = [r.atoms[[n[0] in "NO" for n in r.atoms.names]] for r in ligs]
    ca, rca = prot.select_atoms("name CA"), rprot.select_atoms("name CA")
    pheavy = prot.select_atoms("not name H*")
    res_of_atom = pheavy.resindices
    prot_polar = pheavy[[n[0] in "NO" for n in pheavy.names]]
    prot_polar_res = prot_polar.resindices

    _whole(rprot, rligs, ref.dimensions[:3])
    rca_xyz = rca.positions.copy()
    rlig_xyz = [h.positions.copy() for h in rlig_h]
    pockets, initial = [], []
    for j in range(len(ligs)):
        d = np.linalg.norm(rca_xyz[:, None] - rlig_xyz[j][None], axis=2).min(1)
        m = d < POCKET_CUT
        pockets.append(m if m.sum() >= 4 else np.ones(len(rca_xyz), bool))
        rpheavy = rprot.select_atoms("not name H*")
        pair = capped_distance(rlig_xyz[j], rpheavy.positions, CONTACT_CUT, return_distances=False)
        initial.append(sorted(set(rpheavy.resindices[pair[:, 1]])) if len(pair) else [])

    NL = len(ligs)
    lip_p = u.select_atoms("resname PC and name P*")  # one phosphorus per POPC
    has_membrane = len(lip_p) > 10
    apl, thick = np.full(nf, np.nan), np.full(nf, np.nan)
    boxes = np.zeros((nf, 3))
    t = np.zeros(nf)
    rmsd = np.zeros((nf, NL))
    shift = np.zeros((nf, NL))
    ca_rmsd = np.zeros(nf)
    retain = np.zeros((nf, NL))
    cont = [dict() for _ in range(NL)]  # resindex -> frames in contact
    hb = [dict() for _ in range(NL)]  # (ligand atom, resindex) -> frames
    ca_all = np.zeros((nf, len(rca_xyz), 3))
    for k, fi in enumerate(frames):
        ts = u.trajectory[fi]
        t[k] = ts.time / 1000
        _whole(prot, ligs, ts.dimensions[:3])
        cax = ca.positions
        R, pc, qc = _kabsch(cax, rca_xyz)
        fitted = (cax - pc) @ R.T + qc
        ca_all[k] = fitted
        boxes[k] = ts.dimensions[:3]
        if has_membrane:
            P = lip_p.positions
            far = capped_distance(
                np.c_[P[:, :2], np.zeros(len(P))],
                np.c_[pheavy.positions[:, :2], np.zeros(len(pheavy))],
                10.0,
                box=np.array([*ts.dimensions[:2], 1000.0, 90, 90, 90], dtype=np.float32),
                return_distances=False,
            )
            near = set(far[:, 0]) if len(far) else set()
            zmid = np.median(P[:, 2])
            keep = np.array([i not in near for i in range(len(P))])
            upper, lower = P[:, 2] > zmid, P[:, 2] <= zmid
            if (upper & keep).sum() > 5 and (lower & keep).sum() > 5:
                areas = np.full(
                    len(P), np.nan
                )  # cells use every lipid; only lipids far from the protein are averaged
                for leaflet in (upper, lower):
                    areas[leaflet] = _voronoi_areas(P[leaflet, :2], ts.dimensions[:2])
                apl[k] = np.nanmean(areas[keep])
                thick[k] = P[upper & keep, 2].mean() - P[lower & keep, 2].mean()
        ca_rmsd[k] = np.sqrt(((fitted - rca_xyz) ** 2).sum(1).mean())
        for j in range(NL):
            R, pc, qc = _kabsch(cax[pockets[j]], rca_xyz[pockets[j]])
            x = (lig_h[j].positions - pc) @ R.T + qc
            rmsd[k, j] = np.sqrt(((x - rlig_xyz[j]) ** 2).sum(1).mean())
            shift[k, j] = np.linalg.norm(x.mean(0) - rlig_xyz[j].mean(0))
            pair = capped_distance(lig_h[j].positions, pheavy.positions, CONTACT_CUT, return_distances=False)
            now = set(res_of_atom[pair[:, 1]]) if len(pair) else set()
            for r in now:
                cont[j][r] = cont[j].get(r, 0) + 1
            retain[k, j] = len(now & set(initial[j])) / max(len(initial[j]), 1)
            pl = polar[j]
            if len(pl) and len(prot_polar):
                pr = capped_distance(pl.positions, prot_polar.positions, HBOND_CUT, return_distances=False)
                for a, b in {(pl.names[a_], prot_polar_res[b_]) for a_, b_ in pr}:
                    hb[j][(a, b)] = hb[j].get((a, b), 0) + 1

    half = t >= t[-1] / 2
    resname = _labels(run, prot)
    prod_ns = float(t[-1])
    ligands = []
    for j in range(NL):
        top = sorted(cont[j].items(), key=lambda kv: -kv[1])[:10]
        topb = sorted(hb[j].items(), key=lambda kv: -kv[1])[:6]
        ligands.append(
            dict(
                copy=j + 1,
                rmsd_mean=float(rmsd[:, j].mean()),
                rmsd_last_half=float(rmsd[half, j].mean()),
                rmsd_max=float(rmsd[:, j].max()),
                shift_last_half=float(shift[half, j].mean()),
                retention_last_half=float(retain[half, j].mean()),
                n_initial_contacts=len(initial[j]),
                contacts=[dict(residue=resname[r], occupancy=n / nf) for r, n in top],
                hbonds=[dict(ligand_atom=a, residue=resname[r], occupancy=n / nf) for (a, r), n in topb],
            )
        )
    rmsf = np.sqrt(((ca_all - ca_all.mean(0)) ** 2).sum(2).mean(0))
    q = t >= t[-1] * 0.75
    rep = dict(
        prod_ns=prod_ns,
        frames=nf,
        n_ligand_copies=NL,
        ligands=ligands,
        protein=dict(
            ca_rmsd_last_half=float(ca_rmsd[half].mean()),
            ca_rmsd_first_half=float(ca_rmsd[~half].mean()),
            ca_rmsd_last_quarter=float(ca_rmsd[q].mean()),
            ca_rmsd_max=float(ca_rmsd.max()),
        ),
    )
    if has_membrane:
        rep["membrane"] = dict(
            lipids=int(len(lip_p)),
            apl_last_half=float(np.nanmean(apl[half])),
            apl_first_half=float(np.nanmean(apl[~half])),
            thickness_last_half=float(np.nanmean(thick[half])),
            box_xy_last_half=float(boxes[half, :2].mean()),
            box_z_last_half=float(boxes[half, 2].mean()),
        )
    rep["verdict"] = verdict(rep)
    _figures(out, t, rmsd, shift, ca_rmsd, rmsf, retain, ligands, rca, NL)
    if has_membrane:
        _membrane_figure(out, t, apl, thick)
    (out / "report.json").write_text(json.dumps(rep, indent=1))
    (out / "report.md").write_text(to_markdown(rep))
    return rep


def verdict(rep: dict) -> dict:
    """Fixed rules, thresholds stated in the text. Returns {'summary': [...], 'limits': [...]}"""
    lines, ns = [], rep["prod_ns"]
    for l in rep["ligands"]:
        r, sh, ret = l["rmsd_last_half"], l["shift_last_half"], l["retention_last_half"]
        if r < 2.0 and sh < 2.5:
            pose = "stayed close to the starting pose"
        elif r < 4.0 and sh < 5.0:
            pose = "moved moderately from the starting pose (still in the same region)"
        else:
            pose = "moved substantially from the starting pose and may have rearranged or left the site"
        keep = "kept most of" if ret >= 0.7 else ("kept about half of" if ret >= 0.4 else "lost most of")
        txt = (
            f"Ligand copy {l['copy']} {pose}: second-half RMSD {r:.1f} A, centre shifted {sh:.1f} A, and it {keep} its "
            f"{l['n_initial_contacts']} starting contact residues ({ret * 100:.0f}% on average)."
        )
        if l["hbonds"]:
            h = l["hbonds"][0]
            txt += f" Most persistent polar contact: {h['ligand_atom']} to {h['residue']} ({h['occupancy'] * 100:.0f}% of frames, distance criterion only)."
        lines.append(txt)
    p = rep["protein"]
    drift = p["ca_rmsd_last_quarter"] - p["ca_rmsd_first_half"]
    if p["ca_rmsd_last_half"] > 4.0 or drift > 1.0:
        lines.append(
            f"The protein backbone is still moving away from the start (CA RMSD {p['ca_rmsd_last_half']:.1f} A in the second half): "
            "the simulation has not equilibrated, so treat the ligand results as provisional."
        )
    else:
        lines.append(
            f"The protein backbone looks stable (CA RMSD {p['ca_rmsd_last_half']:.1f} A in the second half, change {drift:+.1f} A)."
        )
    m = rep.get("membrane")
    if m:
        a_l = m["apl_last_half"]
        if 58 <= a_l <= 72 and abs(m["apl_last_half"] - m["apl_first_half"]) < 3:
            lines.append(
                f"The membrane looks equilibrated: area per lipid {a_l:.1f} A^2 away from the protein (POPC at about 303 K is typically 64-68 A^2) "
                f"and P-P thickness {m['thickness_last_half']:.1f} A."
            )
        else:
            lines.append(
                f"The membrane has not settled: area per lipid {a_l:.1f} A^2 (first half {m['apl_first_half']:.1f}); POPC at about 303 K is typically "
                "64-68 A^2. Run longer equilibration before trusting the ligand results."
            )
    limits = [
        "One simulation from one starting structure. Without repeats, a difference between two ligands or two runs is not evidence.",
        "A ligand staying near its starting pose is consistent with a good pose; it does not measure binding affinity.",
        "Ligand motion is measured against the deposited pose after energy minimization, not against frame 0 of production.",
        "Force-field and ligand-charge errors can make a correct pose drift. A drift is a prompt to look, not proof the pose is wrong.",
        "Hydrogen bonds use a distance cutoff only; waters mediating contacts are not analysed.",
    ]
    if ns < 20:
        limits.insert(
            0,
            f"This production run is only {ns:g} ns. That is too short to say a pose is stable; it can only catch obvious failures.",
        )
    elif ns < 100:
        limits.insert(0, f"This production run is {ns:g} ns. Slow rearrangements may not have happened yet.")
    return dict(summary=lines, limits=limits)


def to_markdown(rep: dict) -> str:
    o = [
        "# MD results report",
        "",
        f"Production analysed: {rep['prod_ns']:g} ns ({rep['frames']} frames), {rep['n_ligand_copies']} ligand cop"
        f"{'y' if rep['n_ligand_copies'] == 1 else 'ies'}.",
        "",
        "## Summary",
    ]
    o += [f"- {s}" for s in rep["verdict"]["summary"]]
    o += ["", "## Limits of this result"] + [f"- {s}" for s in rep["verdict"]["limits"]]
    for l in rep["ligands"]:
        o += ["", f"## Ligand copy {l['copy']}", "", "| Residue | Contact occupancy |", "|---|---|"]
        o += [f"| {c['residue']} | {c['occupancy'] * 100:.0f}% |" for c in l["contacts"]]
        if l["hbonds"]:
            o += ["", "| Ligand atom | Residue | Polar contact occupancy |", "|---|---|---|"]
            o += [
                f"| {h['ligand_atom']} | {h['residue']} | {h['occupancy'] * 100:.0f}% |" for h in l["hbonds"]
            ]
    return "\n".join(o) + "\n"


def _figures(out, t, rmsd, shift, ca_rmsd, rmsf, retain, ligands, rca, NL):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from scipy.ndimage import uniform_filter1d

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.color": "#e4e8ee",
            "axes.titleweight": "bold",
            "axes.titlelocation": "left",
            "legend.frameon": False,
            "savefig.dpi": 200,
        }
    )
    sm = lambda y: uniform_filter1d(y, 5, mode="nearest") if len(y) > 5 else y
    if NL:
        fig, ax = plt.subplots(1, 2, figsize=(12, 4))
        for j in range(NL):
            ax[0].plot(t, sm(rmsd[:, j]), color=OI[j % 6], lw=1.8, label=f"Copy {j + 1}")
            ax[1].plot(t, sm(shift[:, j]), color=OI[j % 6], lw=1.8)
        ax[0].set(xlabel="Time (ns)", ylabel="Ligand RMSD (A)", title="Distance from the starting pose")
        ax[1].set(xlabel="Time (ns)", ylabel="Centre shift (A)", title="How far the ligand centre moved")
        if NL > 1:
            ax[0].legend(fontsize=8)
        fig.savefig(out / "01_ligand_pose.png", bbox_inches="tight", facecolor="white")
        plt.close(fig)
    fig, ax = plt.subplots(1, 2, figsize=(12, 4))
    ax[0].plot(t, sm(ca_rmsd), color=OI[0], lw=1.8)
    ax[0].set(xlabel="Time (ns)", ylabel="CA RMSD (A)", title="Protein backbone stability")
    ax[1].plot(np.arange(len(rmsf)), rmsf, color=OI[2], lw=1.2)
    ax[1].set(xlabel="Residue index", ylabel="CA fluctuation (A)", title="Per-residue flexibility")
    fig.savefig(out / "02_protein.png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    if NL:
        fig, ax = plt.subplots(
            1, 3, figsize=(16, 4.2), gridspec_kw={"width_ratios": [1.1, 1, 1], "wspace": 0.7}
        )
        for j in range(NL):
            ax[0].plot(t, sm(retain[:, j] * 100), color=OI[j % 6], lw=1.8, label=f"Copy {j + 1}")
        ax[0].set(
            xlabel="Time (ns)", ylabel="Starting contacts kept (%)", ylim=(0, 105), title="Contact retention"
        )
        l0 = ligands[0]
        ax[1].barh(
            [c["residue"] for c in l0["contacts"]][::-1],
            [c["occupancy"] * 100 for c in l0["contacts"]][::-1],
            color=OI[0],
        )
        ax[1].set(xlabel="Frames in contact (%)", title="Top contact residues (copy 1)")
        if l0["hbonds"]:
            ax[2].barh(
                [f"{h['ligand_atom']} - {h['residue']}" for h in l0["hbonds"]][::-1],
                [h["occupancy"] * 100 for h in l0["hbonds"]][::-1],
                color=OI[1],
            )
        ax[2].set(xlabel="Frames within 3.5 A (%)", title="Polar contacts (copy 1)")
        fig.savefig(out / "03_interactions.png", bbox_inches="tight", facecolor="white")
        plt.close(fig)


def _membrane_figure(out, t, apl, thick):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1, 2, figsize=(12, 4))
    ax[0].plot(t, apl, color=OI[0], lw=1.8)
    ax[0].axhspan(64, 68, color="#009E73", alpha=0.15, label="typical POPC range")
    ax[0].set(xlabel="Time (ns)", ylabel="Area per lipid (A^2)", title="Lipid packing away from the protein")
    ax[0].legend(fontsize=8)
    ax[1].plot(t, thick, color=OI[1], lw=1.8)
    ax[1].set(xlabel="Time (ns)", ylabel="P-P thickness (A)", title="Bilayer thickness")
    fig.savefig(out / "04_membrane.png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
