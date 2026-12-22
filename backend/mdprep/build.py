"""Assemble the Amber system with tleap: soluble (water box + salt) now; membrane insertion is a separate step."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .changelog import ChangeLog
from .forcefields import Choice, resolve

HEADER = """source leaprc.protein.ff14SB
source leaprc.water.tip3p
source leaprc.gaff2
loadamberparams {lig}/LIG.frcmod
loadoff {lig}/LIG.lib
"""


def tleap(script: str, cwd: Path, name: str) -> str:
    (cwd / f"{name}.in").write_text(script)
    r = subprocess.run(["tleap", "-f", f"{name}.in"], cwd=cwd, capture_output=True, text=True)
    out = r.stdout + r.stderr
    (cwd / f"{name}.log").write_text(out)
    if "FATAL" in out or "Errors = 0" not in out:
        bad = [l for l in out.splitlines() if "FATAL" in l or "Error" in l or "Could not" in l][:6]
        raise RuntimeError(f"tleap failed in {name}: " + " | ".join(bad))
    return out


def unit_charge(out: str) -> float:
    m = re.search(r"Total unperturbed charge:\s+(-?[\d.]+)", out)
    if not m:
        raise RuntimeError("tleap did not report a net charge")
    return float(m.group(1))


def build_soluble(
    workdir: Path,
    has_ligand: bool,
    buffer: float,
    salt: float,
    log: ChangeLog,
    bonds: list[str] | None = None,
    ff: Choice | None = None,
) -> None:
    lig, ff = "lig", ff or resolve()
    head = ff.header() + (f"loadamberparams {lig}/LIG.frcmod\nloadoff {lig}/LIG.lib\n" if has_ligand else "")
    load = "SYS = loadpdb complex.pdb\n"
    complex_pdb = (workdir / "protein_capped.pdb").read_text().replace("END\n", "")
    if has_ligand:
        complex_pdb += (workdir / "ligands.pdb").read_text()
    if (workdir / "extras.pdb").exists():  # crystal waters and ions kept by the user (advanced mode)
        complex_pdb += (workdir / "extras.pdb").read_text().replace("END\n", "")
    (workdir / "complex.pdb").write_text(complex_pdb)
    load += "".join(b + "\n" for b in bonds or [])
    out = tleap(head + load + f"solvatebox SYS {ff.water.box} {buffer}\ncharge SYS\nquit\n", workdir, "leap_probe")
    q = unit_charge(out)
    n_wat = (
        int(re.search(r"Added (\d+) residues", out).group(1))
        if re.search(r"Added (\d+) residues", out)
        else 0
    )
    n_salt = int(round(salt * n_wat / 55.5))  # 55.5 M water
    ion_cmds = []
    if round(q) < 0:
        ion_cmds.append(f"addionsrand SYS K+ {-round(q)}")
    elif round(q) > 0:
        ion_cmds.append(f"addionsrand SYS Cl- {round(q)}")
    if n_salt:
        ion_cmds.append(f"addionsrand SYS K+ {n_salt} Cl- {n_salt}")
    final = (
        head
        + load
        + f"solvatebox SYS {ff.water.box} {buffer}\n"
        + "\n".join(ion_cmds)
        + "\ncharge SYS\nsaveamberparm SYS sys.prmtop sys.inpcrd\nsavepdb SYS sys.pdb\nquit\n"
    )
    out2 = tleap(final, workdir, "leap_final")
    log.add(
        "System",
        "Solvation and ions",
        [
            ("Net charge before ions", f"{q:+.4f}"),
            ("Waters", n_wat),
            ("Water model", ff.water.label),
            ("Buffer", f"{buffer:.0f} \u00c5"),
            ("Neutralizing ions", f"{abs(round(q))} {'K+' if q < 0 else 'Cl-'}"),
            ("Salt", f"{salt} M KCl ({n_salt} pairs)"),
            ("Final net charge", f"{unit_charge(out2):+.4f}"),
        ],
    )


_RELAX_IN = """hydrogen relaxation
 &cntrl
  imin=1, maxcyc={steps}, ncyc={half}, ntb=1, cut=9.0,
  ntr=1, restraint_wt=100.0, restraintmask='!@H=',
 /
"""


def relax_hydrogens(workdir: Path, log: ChangeLog, steps: int = 1000) -> bool:
    """Minimize only the hydrogens (every heavy atom held) so clashing methyl and polar hydrogens settle before GROMACS
    sees the system. Best effort: on any failure the built coordinates are kept."""
    (workdir / "relax_h.in").write_text(_RELAX_IN.format(steps=steps, half=steps // 2))
    cmd = ["sander", "-O", "-i", "relax_h.in", "-o", "relax_h.out", "-p", "sys.prmtop", "-c", "sys.inpcrd"]
    cmd += ["-ref", "sys.inpcrd", "-r", "sys_relaxed.rst7"]
    try:
        r = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=1800)
        ok = r.returncode == 0 and (workdir / "sys_relaxed.rst7").exists()
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        log.add("System", "Hydrogen relaxation", [("Result", "skipped (sander did not finish); built coordinates kept")], level="warning")
        return False
    energies = re.findall(r"^\s+\d+\s+(-?\d\.\d+E[+-]\d+)", (workdir / "relax_h.out").read_text(), flags=re.M)
    (workdir / "sys.inpcrd").replace(workdir / "sys_prerelax.inpcrd")
    (workdir / "sys_relaxed.rst7").replace(workdir / "sys.inpcrd")
    rows = [("Method", f"sander minimization, {steps} steps, all heavy atoms held"), ("Hydrogens moved", "only")]
    if energies:
        rows.append(("Potential energy (kcal/mol)", f"{float(energies[0]):.0f} to {float(energies[-1]):.0f}"))
    log.add("System", "Hydrogen relaxation", rows)
    return True
