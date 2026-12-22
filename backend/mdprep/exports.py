"""Amber and OpenMM input bundles written from the built Amber system, next to the GROMACS files."""

from __future__ import annotations

import shutil
from pathlib import Path

from . import forcefields
from .changelog import ChangeLog

FORMATS = tuple(forcefields.FORMATS)
FIXED = "!(:WAT,Na+,Cl-,K+,PA,PC,OL)&!@H="  # restrained: solute heavy atoms

_MIN = """minimization
&cntrl
  imin=1, maxcyc=5000, ncyc=2500, ntb=1, cut=10.0,
  ntr=1, restraint_wt=10.0, restraintmask='{fixed}',
/
"""
_EQUIL = """equilibration, restrained NVT
&cntrl
  imin=0, irest=0, ntx=1, nstlim=250000, dt=0.002, ntc=2, ntf=2, cut=10.0,
  ntb=1, ntt=3, gamma_ln=2.0, temp0={temp}, tempi={temp}, ig=-1,
  ntpr=5000, ntwx=25000, ntwr=25000, ntr=1, restraint_wt=5.0, restraintmask='{fixed}',
/
"""
_PROD = """production, NPT
&cntrl
  imin=0, irest=1, ntx=5, nstlim={steps}, dt=0.002, ntc=2, ntf=2, cut=10.0,
  ntb=2, ntp=1, barostat=2, taup=2.0, ntt=3, gamma_ln=2.0, temp0={temp}, ig=-1,
  ntpr=5000, ntwx=25000, ntwr=25000,
/
"""
_AMBER_RUN = """#!/bin/bash
# Minimization, restrained equilibration and production. Uses pmemd.cuda when present, otherwise sander.
set -e
cd "$(dirname "$0")"
MD=${MD:-$(command -v pmemd.cuda || command -v pmemd || command -v sander)}
$MD -O -i min.in -p system.prmtop -c system.rst7 -ref system.rst7 -o min.out -r min.rst7
$MD -O -i equil.in -p system.prmtop -c min.rst7 -ref min.rst7 -o equil.out -r equil.rst7 -x equil.nc
$MD -O -i prod.in -p system.prmtop -c equil.rst7 -o prod.out -r prod.rst7 -x prod.nc
"""
_OPENMM_RUN = '''"""Minimize, equilibrate and run production with OpenMM from the Amber files."""
import sys

from openmm import LangevinMiddleIntegrator, MonteCarloBarostat, Platform, unit
from openmm.app import AmberInpcrdFile, AmberPrmtopFile, DCDReporter, PME, HBonds, Simulation, StateDataReporter

TEMP, PROD_NS = {temp}, {ns}
prmtop, inpcrd = AmberPrmtopFile("system.prmtop"), AmberInpcrdFile("system.rst7")
system = prmtop.createSystem(nonbondedMethod=PME, nonbondedCutoff=1.0 * unit.nanometer, constraints=HBonds)
system.addForce(MonteCarloBarostat(1.0 * unit.bar, TEMP * unit.kelvin))
integrator = LangevinMiddleIntegrator(TEMP * unit.kelvin, 1.0 / unit.picosecond, 0.002 * unit.picoseconds)
sim = Simulation(prmtop.topology, system, integrator)
sim.context.setPositions(inpcrd.positions)
if inpcrd.boxVectors is not None:
    sim.context.setPeriodicBoxVectors(*inpcrd.boxVectors)
print("platform:", sim.context.getPlatform().getName(), file=sys.stderr)
sim.minimizeEnergy(maxIterations=5000)
sim.context.setVelocitiesToTemperature(TEMP * unit.kelvin)
sim.reporters.append(StateDataReporter("prod.csv", 5000, step=True, potentialEnergy=True, temperature=True, density=True))
sim.reporters.append(DCDReporter("prod.dcd", 25000))
sim.step(int(PROD_NS * 500000))
sim.saveState("prod_state.xml")
'''


def write_amber(workdir: Path, temperature: float, prod_ns: float, log: ChangeLog) -> Path:
    out = workdir / "amber"
    out.mkdir(exist_ok=True)
    shutil.copy(workdir / "sys.prmtop", out / "system.prmtop")
    shutil.copy(workdir / "sys.inpcrd", out / "system.rst7")
    (out / "min.in").write_text(_MIN.format(fixed=FIXED))
    (out / "equil.in").write_text(_EQUIL.format(temp=temperature, fixed=FIXED))
    (out / "prod.in").write_text(_PROD.format(temp=temperature, steps=int(prod_ns * 500000)))
    (out / "run.sh").write_text(_AMBER_RUN)
    (out / "run.sh").chmod(0o755)
    log.add(
        "Amber",
        "Amber inputs",
        [
            ("Files", "system.prmtop, system.rst7, min.in, equil.in, prod.in, run.sh"),
            ("Engine", "pmemd.cuda, pmemd or sander"),
            ("Equilibration", "0.5 ns NVT, heavy-atom restraint 5 kcal/mol/Å²"),
            ("Production", f"{prod_ns:g} ns NPT at {temperature} K"),
        ],
    )
    return out


def write_openmm(workdir: Path, temperature: float, prod_ns: float, log: ChangeLog) -> Path:
    out = workdir / "openmm"
    out.mkdir(exist_ok=True)
    shutil.copy(workdir / "sys.prmtop", out / "system.prmtop")
    shutil.copy(workdir / "sys.inpcrd", out / "system.rst7")
    (out / "run_openmm.py").write_text(_OPENMM_RUN.format(temp=temperature, ns=prod_ns))
    log.add(
        "OpenMM",
        "OpenMM inputs",
        [
            ("Files", "system.prmtop, system.rst7, run_openmm.py"),
            ("Constraints", "h-bonds, rigid water"),
            ("Production", f"{prod_ns:g} ns NPT at {temperature} K, MonteCarloBarostat 1 bar"),
        ],
    )
    return out
