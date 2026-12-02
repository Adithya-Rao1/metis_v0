"""Which external programs and Python packages the MD tools can use on this server."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from pathlib import Path

PYTHON_BIN = str(
    Path(sys.executable).parent
)  # pip-installed programs (pdb2pqr, propka) live next to the interpreter


def search_path() -> str:
    """PATH with the interpreter's own bin directory added, for both the checks here and the child processes."""
    return os.pathsep.join([p for p in (PYTHON_BIN, os.environ.get("PATH", "")) if p])


def which(name: str) -> str | None:
    return shutil.which(name, path=search_path())


PROGRAMS = {
    "gromacs": ("gmx", "gmx_mpi"),
    "tleap": ("tleap",),
    "antechamber": ("antechamber",),
    "pdb2pqr": ("pdb2pqr",),
}
PACKAGES = ("gemmi", "parmed", "MDAnalysis", "matplotlib")
PREP_NEEDS = ("tleap", "antechamber", "pdb2pqr", "gemmi", "parmed")
ANALYSIS_NEEDS = ("MDAnalysis", "matplotlib")


def availability() -> dict[str, bool]:
    out = {k: any(which(x) for x in names) for k, names in PROGRAMS.items()}
    out.update({p: importlib.util.find_spec(p) is not None for p in PACKAGES})
    return out


def missing(needs: tuple[str, ...]) -> list[str]:
    have = availability()
    return [n for n in needs if not have[n]]
