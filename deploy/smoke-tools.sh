#!/bin/sh
# Run the MD prep programs for real (not just `command -v`) inside the image, from a scratch folder. Used by
# .github/workflows/image.yml; uses only what the image has (python, rdkit, the programs on PATH). Exits non-zero on the
# first failure. AmberTools' wrapper scripts find their data from their own location, so this fails if a program is
# reached through a symlink or AMBERHOME is wrong, which `command -v` cannot show.
set -eu
cd "$(mktemp -d)"
python - <<'PY'
from rdkit import Chem
from rdkit.Chem import AllChem
m = Chem.AddHs(Chem.MolFromSmiles("CCO")); AllChem.EmbedMolecule(m, randomSeed=7); AllChem.MMFFOptimizeMolecule(m)
Chem.MolToMolFile(m, "eth.sdf")
PY
printf 'source leaprc.protein.ff19SB\nsource leaprc.gaff2\nsource leaprc.water.tip3p\nquit\n' > leap1.in
tleap -f leap1.in > leap1.log 2>&1 || true
grep -q "Errors = 0" leap1.log || { cat leap1.log; echo "tleap could not load the force fields"; exit 1; }
antechamber -i eth.sdf -fi sdf -o eth.mol2 -fo mol2 -c bcc -nc 0 -at gaff2 -rn LIG -pf y > ante.log 2>&1 || { tail -20 ante.log; exit 1; }
test -s eth.mol2
parmchk2 -i eth.mol2 -f mol2 -o eth.frcmod -s gaff2
printf 'source leaprc.gaff2\nloadamberparams eth.frcmod\nLIG = loadmol2 eth.mol2\ncheck LIG\nsaveamberparm LIG eth.prmtop eth.inpcrd\nquit\n' > leap2.in
tleap -f leap2.in > leap2.log 2>&1 || true
test -s eth.prmtop || { cat leap2.log; echo "tleap could not build a ligand topology"; exit 1; }
packmol-memgen --help > /dev/null
command -v memembed > /dev/null
echo "tools run: tleap, antechamber (sqm), parmchk2, packmol-memgen; memembed present; fpocket at $METIS_FPOCKET: $(test -x "$METIS_FPOCKET" && echo ok)"
