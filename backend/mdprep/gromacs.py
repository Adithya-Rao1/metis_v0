"""Convert the Amber system to GROMACS, add position restraints per molecule type, and write MDP files plus a run script."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .changelog import ChangeLog

WATER_IONS = {"WAT", "HOH", "K+", "Na+", "Cl-", "NA", "K", "CL"}
LIPIDS = {"PA", "PC", "OL"}  # Lipid21 POPC residues: lipids are not position-restrained
COMMON = """cutoff-scheme = Verlet
coulombtype = PME
rcoulomb = 1.0
vdwtype = cutoff
vdw-modifier = force-switch
rvdw-switch = 0.9
rvdw = 1.0
DispCorr = no
constraints = h-bonds
constraint-algorithm = lincs
pbc = xyz
"""


def convert(workdir: Path, log: ChangeLog) -> None:
    import parmed as pmd

    p = pmd.load_file(str(workdir / "sys.prmtop"), str(workdir / "sys.inpcrd"))
    p.save(str(workdir / "system.top"), format="gromacs", overwrite=True)
    four_site = _rigidify_four_site_water(workdir / "system.top")
    p.save(str(workdir / "system.gro"), overwrite=True)
    q = _net_charge(workdir / "system.top")
    log.add(
        "GROMACS",
        "Topology conversion",
        [
            ("Atoms", len(p.atoms)),
            ("Net charge", f"{q:+.6f}"),
            ("Converter", "ParmEd (Amber to GROMACS)"),
            *([("Water", "rigid 4-site: SETTLE plus a virtual site on the HOH bisector")] if four_site else []),
        ],
    )
    if abs(q) > 1e-4:
        log.warn(
            "GROMACS",
            "Residual net charge",
            [
                ("Topology net charge", f"{q:+.6f} e"),
                ("grompp threshold", "1e-4 e"),
                ("grompp warning", "Ewald electrostatics with net charge, 1 per stage"),
                ("run.sh", "-maxwarn 1 on every grompp call"),
                ("Other warnings", "stop the run"),
            ],
        )


_FOUR_SITE_WATER = re.compile(
    r"(\[ *moleculetype *\]\s*;[^\n]*\n\s*WAT\s+\d+\s*\n.*?\[ *atoms *\][^\n]*\n(?:[^\n]*\n)*?)"
    r"(\s*4\s+EP\s+1\s+WAT\s+EPW[^\n]*\n)\s*\[ *bonds *\][^\n]*\n;[^\n]*\n((?:\s*\d+\s+\d+\s+1\s+[\d.]+\s+[\d.]+\s*\n){4})",
    re.S,
)


def _rigidify_four_site_water(top_path: Path) -> bool:
    """ParmEd writes a 4-site water as a harmonic molecule with a massless atom; GROMACS needs SETTLE for O,H,H and a
    virtual site for the charge. The geometry comes from the written bond lengths. True when a 4-site water was rewritten."""
    top = top_path.read_text()
    m = _FOUR_SITE_WATER.search(top)
    if not m:
        return False
    d = {}
    for ln in filter(str.strip, m.group(3).splitlines()):
        i, j, _, r0, _ = ln.split()
        d[(int(i), int(j))] = float(r0)
    doh, dhh, dom = d[(1, 2)], d[(2, 3)], d[(1, 4)]
    ab = dom / (2 * doh * math.sqrt(1 - (dhh / 2 / doh) ** 2))
    block = (
        m.group(1)
        + m.group(2)
        + f"\n[ settles ]\n1 1 {doh:.6f} {dhh:.6f}\n\n[ virtual_sites3 ]\n4 1 2 3 1 {ab:.9f} {ab:.9f}\n\n"
        + "[ exclusions ]\n1 2 3 4\n2 1 3 4\n3 1 2 4\n4 1 2 3\n\n"
    )
    top_path.write_text(top[: m.start()] + block + top[m.end() :])
    return True


def _net_charge(top_path: Path) -> float:
    """Summed charge of the written topology, as GROMACS adds it up (molecule charge x copies)."""
    top = top_path.read_text()
    totals = {}
    for blk in re.split(r"(?=\[ *moleculetype *\])", top):
        m = re.match(r"\[ *moleculetype *\]\s*;[^\n]*\n\s*(\S+)", blk)
        at = re.search(r"\[ *atoms *\][^\n]*\n(.*?)(?=\n\s*\[|\Z)", blk, re.S)
        if m and at:
            rows = [
                ln.split() for ln in at.group(1).splitlines() if ln.strip() and not ln.strip().startswith(";")
            ]
            totals[m.group(1)] = sum(float(f[6]) for f in rows if len(f) > 6 and f[0].isdigit())
    mol = re.search(r"\[ *molecules *\][^\n]*\n(.*)", top, re.S).group(1)
    return sum(
        totals[f[0]] * int(f[1])
        for f in (ln.split() for ln in mol.splitlines())
        if len(f) > 1 and f[0] in totals
    )


PROTEIN_RES = {
    "ALA", "ARG", "ASN", "ASP", "ASH", "CYS", "CYX", "CYM", "GLN", "GLU", "GLH", "GLY", "HIS", "HID", "HIE", "HIP",
    "ILE", "LEU", "LYS", "LYN", "MET", "PHE", "PRO", "SER", "THR", "TRP", "TYR", "VAL", "ACE", "NME",
}  # fmt: skip
BACKBONE = {"N", "CA", "C", "O"}
SELECTIONS = ("heavy", "backbone", "ligand_heavy", "none")


def add_restraints(workdir: Path, log: ChangeLog, selection: str = "heavy") -> None:
    """Position restraints, one include per molecule type whose first residue is not water/ions. `selection`: heavy (all
    heavy atoms, the standard), backbone (N, CA, C, O of protein), ligand_heavy (heavy atoms of non-protein molecules), none."""
    if selection not in SELECTIONS:
        raise ValueError(f"unknown restraint selection {selection!r}")
    top = (workdir / "system.top").read_text()
    parts = re.split(r"(?=\[ *moleculetype *\])", top)
    out, n_types = [], 0
    for blk in parts:
        m = re.match(r"\[ *moleculetype *\]\s*;[^\n]*\n\s*(\S+)", blk)
        if m:
            name = m.group(1)
            at = re.search(r"\[ *atoms *\][^\n]*\n(.*?)(?=\n\s*\[|\Z)", blk, re.S)
            heavy, first_res, residues = [], None, set()
            for ln in at.group(1).splitlines():
                if ln.strip().startswith(";") or not ln.strip():
                    continue
                f = ln.split()
                if len(f) < 5 or not f[0].isdigit():
                    continue
                first_res = first_res or f[3]
                residues.add(f[3])
                if not f[4].startswith("H") and (selection != "backbone" or f[4] in BACKBONE):
                    heavy.append(int(f[0]))
            is_protein = bool(residues & PROTEIN_RES)
            if selection == "none" or (selection == "backbone" and not is_protein) or (selection == "ligand_heavy" and is_protein):
                heavy = []
            if first_res not in WATER_IONS | LIPIDS and heavy:
                (workdir / f"posre_{name}.itp").write_text(
                    "[ position_restraints ]\n; atom type fx fy fz\n"
                    + "".join(f"{i:6d} 1 POSRES_FC POSRES_FC POSRES_FC\n" for i in heavy)
                )
                blk = blk.rstrip("\n") + f'\n\n#ifdef POSRES\n#include "posre_{name}.itp"\n#endif\n\n'
                n_types += 1
        out.append(blk)
    (workdir / "system_posres.top").write_text("".join(out))
    groups = {"System": [], "Solute": [], "Solvent": []}
    for i, ln in enumerate((workdir / "system.gro").read_text().splitlines()[2:-1], 1):
        groups["System"].append(i)
        groups["Solvent" if ln[5:10].strip() in WATER_IONS else "Solute"].append(i)
    with open(workdir / "index.ndx", "w") as f:
        for k, v in groups.items():
            f.write(f"[ {k} ]\n")
            for j in range(0, len(v), 15):
                f.write(" ".join(map(str, v[j : j + 15])) + "\n")
    log.add(
        "GROMACS",
        "Restraints and groups",
        [
            ("Solute molecule types", n_types),
            ("Position restraints", {"heavy": "heavy atoms (POSRES)", "backbone": "protein backbone N, CA, C, O (POSRES)", "ligand_heavy": "ligand heavy atoms (POSRES)", "none": "none"}[selection]),
            ("Index groups", "Solute, Solvent"),
        ],
    )


STAGES = [  # name, steps, restraint kJ/mol/nm2, pressure coupling, gen_vel (the standard equilibration, 2 fs steps)
    ("nvt", 50000, 1000, False, True),
    ("npt1", 100000, 1000, True, False),
    ("npt2", 100000, 200, True, False),
    ("npt3", 1000000, 100, True, False),
    ("npt4", 2500000, 50, True, False),
]
TCOUPL = {"v-rescale": "V-rescale", "nose-hoover": "Nose-Hoover"}
PCOUPL = {"c-rescale": "C-rescale", "parrinello-rahman": "Parrinello-Rahman"}
STAGES_FILE = "stages.json"  # ordered stage names, read by simulation.progress and run.sh


def _equil_stages(protocol) -> list[tuple[str, int, int, bool, bool]]:
    """(name, steps, restraint fc, pressure coupling, gen_vel) for each equilibration stage."""
    if protocol is None or protocol.equil is None:
        return list(STAGES)
    out = []
    for i, s in enumerate(protocol.equil, 1):
        out.append((f"eq{i}", max(1, round(s.ns * 1000 / 0.002)), s.restraint_fc, s.ensemble == "NPT", i == 1))
    return out


def write_protocol(
    workdir: Path, membrane: bool, prod_ns: float, temperature: float, log: ChangeLog, protocol=None
) -> None:
    """Write em/equilibration/production MDP files, run.sh and stages.json. With `protocol` None (the standard flow) the output
    is exactly what it always was; with a Protocol every field changes only the lines it names."""
    from . import advanced as adv

    p = protocol
    temperature = (p.temperature if p is not None and p.temperature is not None else temperature)
    prod_ns = p.prod.ns if p is not None and p.prod.ns is not None else prod_ns
    em = p.em if p is not None else adv.EM()
    no_restraint = p is not None and p.restraints.selection == "none"
    thermo = p.thermostat if p is not None else adv.Thermostat()
    baro = p.barostat if p is not None else adv.Barostat()
    out_cfg = p.output if p is not None else adv.Output()
    prod_cfg = p.prod if p is not None else adv.Prod()
    seed = p.seed if p is not None else 20260101
    over = p.mdp_overrides if p is not None else {}
    stages = _equil_stages(p)
    fcz = lambda fc: 0 if no_restraint else fc  # noqa: E731 - restraint force constants are dropped when none are wanted
    dt_ps = prod_cfg.dt_fs / 1000.0

    pc = "semiisotropic" if membrane else "isotropic"
    comp = "4.5e-5 4.5e-5" if membrane else "4.5e-5"
    ref = f"{baro.pressure_bar:.1f} {baro.pressure_bar:.1f}" if membrane else f"{baro.pressure_bar:.1f}"

    def emit(name: str, text: str) -> None:
        (workdir / f"{name}.mdp").write_text(adv.apply_mdp_overrides(text, over))

    em_fc = fcz(em.restraint_fc)
    emit(
        "em",
        (f"define = -DPOSRES -DPOSRES_FC={em_fc}\n" if em_fc else "")
        + f"integrator = steep\nnsteps = {em.steps}\nemtol = {em.emtol:g}\nemstep = 0.001\n"
        + COMMON,
    )

    energy_steps = max(1, round(out_cfg.energy_every_ps / 0.002))

    def md(name, nsteps, fc, press, genvel, xtc=5000, dt=0.002, barostat=None):
        fc = fcz(fc)
        define = f"define = -DPOSRES -DPOSRES_FC={fc}\n" if fc else ""
        vel = (
            f"gen_vel = yes\ngen_temp = {temperature}\ngen_seed = {seed}\ncontinuation = no\n"
            if genvel
            else "gen_vel = no\ncontinuation = yes\n"
        )
        b = barostat or adv.Barostat(type="c-rescale", tau_p_ps=baro.tau_p_ps, pressure_bar=baro.pressure_bar)
        pcoupl = (
            (
                f"pcoupl = {PCOUPL[b.type]}\npcoupltype = {pc}\ntau_p = {b.tau_p_ps}\nref_p = {ref}\ncompressibility = {comp}\n"
                "refcoord_scaling = com\n"
            )
            if press
            else "pcoupl = no\n"
        )
        emit(
            name,
            define
            + f"integrator = md\ndt = {dt}\nnsteps = {nsteps}\nnstenergy = {energy_steps}\nnstlog = {energy_steps}\nnstxout-compressed = {xtc}\n"
            f"tcoupl = {TCOUPL[thermo.type]}\ntc-grps = Solute Solvent\ntau_t = {thermo.tau_t_ps} {thermo.tau_t_ps}\nref_t = {temperature} {temperature}\n"
            + vel
            + pcoupl
            + COMMON,
        )

    for name, steps, fc, press, gv in stages:
        md(name, steps, fc, press, gv)
    prod_steps = int(prod_ns * 500000) if prod_cfg.dt_fs == 2 else max(1, round(prod_ns * 1000 / dt_ps))
    prod_xtc = 25000 if out_cfg.xtc_every_ps == 50.0 and prod_cfg.dt_fs == 2 else max(1, round(out_cfg.xtc_every_ps / dt_ps))
    md("prod", prod_steps, prod_cfg.restraint_fc, True, False, xtc=prod_xtc, dt=0.002 if prod_cfg.dt_fs == 2 else 0.001, barostat=baro)
    names = [s[0] for s in stages]
    (workdir / STAGES_FILE).write_text(json.dumps(["em", *names, "prod"]))
    (workdir / "run.sh").write_text(
        """#!/bin/bash
# Runs minimization, restrained equilibration and production. Needs GROMACS (gmx or gmx_mpi) with a GPU build for speed.
set -e
GMX=${GMX:-$(command -v gmx_mpi || command -v gmx)}
cd "$(dirname "$0")"
$GMX grompp -f em.mdp -c system.gro -r system.gro -p system_posres.top -n index.ndx -o em.tpr@MW@
$GMX mdrun -deffnm em -nb gpu
grep -q "converged to Fmax" em.log || { echo "minimization did not converge"; exit 1; }
prev=em; cpt=""
for s in @STAGES@ prod; do
  $GMX grompp -f $s.mdp -c $prev.gro -r em.gro $cpt -p system_posres.top -n index.ndx -o $s.tpr@MW@
  $GMX mdrun -deffnm $s -cpt 15 -nb gpu -pme gpu -bonded gpu -update gpu
  prev=$s; cpt="-t $s.cpt"
done
""".replace("@MW@", " -maxwarn 1" if abs(_net_charge(workdir / "system.top")) > 1e-4 else "").replace(
            "@STAGES@", " ".join(names)
        )
    )
    (workdir / "run.sh").chmod(0o755)
    ns = lambda steps: f"{steps * 0.002 / 1000:g} ns"  # noqa: E731
    rst = lambda fc: f"restraint {fcz(fc)} kJ/mol/nm\u00b2"  # noqa: E731
    stage_rows = [("Energy minimization", f"steepest descent, {rst(em.restraint_fc)}")]
    for name, steps, fc, press, gv in stages:
        label = name.upper().replace("NPT", "NPT ") if not name.startswith("eq") else name.upper()
        stage_rows.append((label, f"{ns(steps)}, {rst(fc)}" + ("" if press or not name.startswith("eq") else ", NVT")))
    stage_rows.append(("Production", f"{prod_ns:g} ns, " + ("unrestrained" if not prod_cfg.restraint_fc or no_restraint else rst(prod_cfg.restraint_fc))))
    log.add("Protocol", "Simulation stages", stage_rows)
    log.add(
        "Protocol",
        "Integration and coupling",
        [
            ("Time step", "2 fs" if prod_cfg.dt_fs == 2 else f"2 fs equilibration, {prod_cfg.dt_fs} fs production"),
            ("Constraints", "h-bonds (LINCS)"),
            ("Temperature", f"{temperature} K"),
            ("Thermostat", f"{thermo.type.replace('v-rescale', 'V-rescale').replace('nose-hoover', 'Nose-Hoover')}, tau_t {thermo.tau_t_ps:.1f} ps"),
            ("Pressure", f"{baro.pressure_bar:g} bar ({pc})"),
            ("Barostat", f"C-rescale, tau_p {baro.tau_p_ps:.1f} ps" if baro.type == "c-rescale" else f"C-rescale in equilibration, Parrinello-Rahman in production, tau_p {baro.tau_p_ps:.1f} ps"),
            ("Initial velocities", f"generated at {temperature} K, seed {seed}"),
            ("Electrostatics", "PME, cutoff 1.0 nm"),
            ("van der Waals", "force-switch 0.9 to 1.0 nm"),
            ("Restraint reference", "energy-minimized structure"),
        ],
    )
