#!/bin/bash
# Runs minimization, restrained equilibration and production. Needs GROMACS (gmx or gmx_mpi) with a GPU build for speed.
set -e
GMX=${GMX:-$(command -v gmx_mpi || command -v gmx)}
cd "$(dirname "$0")"
$GMX grompp -f em.mdp -c system.gro -r system.gro -p system_posres.top -n index.ndx -o em.tpr
$GMX mdrun -deffnm em -nb gpu
grep -q "converged to Fmax" em.log || { echo "minimization did not converge"; exit 1; }
prev=em; cpt=""
for s in nvt npt1 npt2 npt3 npt4 prod; do
  $GMX grompp -f $s.mdp -c $prev.gro -r em.gro $cpt -p system_posres.top -n index.ndx -o $s.tpr
  $GMX mdrun -deffnm $s -cpt 15 -nb gpu -pme gpu -bonded gpu -update gpu
  prev=$s; cpt="-t $s.cpt"
done
