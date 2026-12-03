"""Convert the Amber system to GROMACS, add position restraints per molecule type, and write MDP files plus a run script."""

from __future__ import annotations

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
    p.save(str(workdir / "system.gro"), overwrite=True)
    q = _net_charge(workdir / "system.top")
    log.add(
        "GROMACS",
        "Topology conversion",
        [("Atoms", len(p.atoms)), ("Net charge", f"{q:+.6f}"), ("Converter", "ParmEd (Amber to GROMACS)")],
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


def add_restraints(workdir: Path, log: ChangeLog) -> None:
    """Heavy-atom position restraints, one include per molecule type whose first residue is not water/ions."""
    top = (workdir / "system.top").read_text()
    parts = re.split(r"(?=\[ *moleculetype *\])", top)
    out, n_types = [], 0
    for blk in parts:
        m = re.match(r"\[ *moleculetype *\]\s*;[^\n]*\n\s*(\S+)", blk)
        if m:
            name = m.group(1)
            at = re.search(r"\[ *atoms *\][^\n]*\n(.*?)(?=\n\s*\[|\Z)", blk, re.S)
            heavy, first_res = [], None
            for ln in at.group(1).splitlines():
                if ln.strip().startswith(";") or not ln.strip():
                    continue
                f = ln.split()
                if len(f) < 5 or not f[0].isdigit():
                    continue
                first_res = first_res or f[3]
                if not f[4].startswith("H"):
                    heavy.append(int(f[0]))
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
            ("Position restraints", "heavy atoms (POSRES)"),
            ("Index groups", "Solute, Solvent"),
        ],
    )


STAGES = [  # name, ns-free spec: (steps, restraint kJ/mol/nm2, pressure coupling, gen_vel)
    ("nvt", 50000, 1000, False, True),
    ("npt1", 100000, 1000, True, False),
    ("npt2", 100000, 200, True, False),
    ("npt3", 1000000, 100, True, False),
    ("npt4", 2500000, 50, True, False),
]


def write_protocol(workdir: Path, membrane: bool, prod_ns: float, temperature: float, log: ChangeLog) -> None:
    pc = "semiisotropic" if membrane else "isotropic"
    comp = "4.5e-5 4.5e-5" if membrane else "4.5e-5"
    ref = "1.0 1.0" if membrane else "1.0"
    (workdir / "em.mdp").write_text(
        "define = -DPOSRES -DPOSRES_FC=1000\nintegrator = steep\nnsteps = 10000\nemtol = 500\nemstep = 0.001\n"
        + COMMON
    )

    def md(name, nsteps, fc, press, genvel, xtc=5000):
        define = f"define = -DPOSRES -DPOSRES_FC={fc}\n" if fc else ""
        vel = (
            f"gen_vel = yes\ngen_temp = {temperature}\ngen_seed = 20260101\ncontinuation = no\n"
            if genvel
            else "gen_vel = no\ncontinuation = yes\n"
        )
        pcoupl = (
            (
                f"pcoupl = C-rescale\npcoupltype = {pc}\ntau_p = 5.0\nref_p = {ref}\ncompressibility = {comp}\n"
                "refcoord_scaling = com\n"
            )
            if press
            else "pcoupl = no\n"
        )
        (workdir / f"{name}.mdp").write_text(
            define
            + f"integrator = md\ndt = 0.002\nnsteps = {nsteps}\nnstenergy = 1000\nnstlog = 1000\nnstxout-compressed = {xtc}\n"
            f"tcoupl = V-rescale\ntc-grps = Solute Solvent\ntau_t = 1.0 1.0\nref_t = {temperature} {temperature}\n"
            + vel
            + pcoupl
            + COMMON
        )

    for name, steps, fc, press, gv in STAGES:
        md(name, steps, fc, press, gv)
    md("prod", int(prod_ns * 500000), 0, True, False, xtc=25000)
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
for s in nvt npt1 npt2 npt3 npt4 prod; do
  $GMX grompp -f $s.mdp -c $prev.gro -r em.gro $cpt -p system_posres.top -n index.ndx -o $s.tpr@MW@
  $GMX mdrun -deffnm $s -cpt 15 -nb gpu -pme gpu -bonded gpu -update gpu
  prev=$s; cpt="-t $s.cpt"
done
""".replace("@MW@", " -maxwarn 1" if abs(_net_charge(workdir / "system.top")) > 1e-4 else "")
    )
    (workdir / "run.sh").chmod(0o755)
    ns = lambda steps: f"{steps * 0.002 / 1000:g} ns"
    stages = [("Energy minimization", "steepest descent, restraint 1000 kJ/mol/nm\u00b2")]
    for name, steps, fc, press, gv in STAGES:
        stages.append((name.upper().replace("NPT", "NPT "), f"{ns(steps)}, restraint {fc} kJ/mol/nm\u00b2"))
    stages.append(("Production", f"{prod_ns:g} ns, unrestrained"))
    log.add("Protocol", "Simulation stages", stages)
    log.add(
        "Protocol",
        "Integration and coupling",
        [
            ("Time step", "2 fs"),
            ("Constraints", "h-bonds (LINCS)"),
            ("Temperature", f"{temperature} K"),
            ("Thermostat", "V-rescale, tau_t 1.0 ps"),
            ("Pressure", f"1 bar ({pc})"),
            ("Barostat", "C-rescale, tau_p 5.0 ps"),
            ("Initial velocities", f"generated at {temperature} K, seed 20260101"),
            ("Electrostatics", "PME, cutoff 1.0 nm"),
            ("van der Waals", "force-switch 0.9 to 1.0 nm"),
            ("Restraint reference", "energy-minimized structure"),
        ],
    )
