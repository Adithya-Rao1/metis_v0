"""MD preparation and analysis: GROMACS inputs for protein-ligand systems and a report on finished trajectories.
Does not run simulations. Exposes `router`."""

from .router import router

__all__ = ["router"]
