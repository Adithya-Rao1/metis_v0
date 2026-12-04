"""Atom-level explanation by feature ablation: remove each Morgan bit present in a molecule, see how the prediction
moves, and share that change over the atoms of the bit's environment. Works with any model; it needs a Morgan block
in the features. The contributions are a reading aid, not a decomposition: they do not sum to the prediction."""

from __future__ import annotations

import numpy as np
from rdkit import Chem
from rdkit.Chem import rdFingerprintGenerator as rfg
from rdkit.Chem.Draw import rdMolDraw2D


def _environment_atoms(mol, atom: int, radius: int) -> set[int]:
    if radius == 0:
        return {atom}
    bonds = Chem.FindAtomEnvironmentOfRadiusN(mol, radius, atom)
    atoms = {atom}
    for b in bonds:
        bond = mol.GetBondWithIdx(b)
        atoms |= {bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()}
    return atoms


def atom_contributions(featurizer, model, smiles: str) -> np.ndarray:
    if not featurizer.kind.startswith("morgan"):
        raise ValueError("explanations need a Morgan feature block (kind 'morgan' or 'morgan+rdkit2d')")
    mol = Chem.MolFromSmiles(smiles)
    gen = rfg.GetMorganGenerator(radius=featurizer.radius, fpSize=featurizer.n_bits)
    out = rfg.AdditionalOutput()
    out.AllocateBitInfoMap()
    gen.GetCountFingerprint(mol, additionalOutput=out)
    x = featurizer.transform([smiles])
    base = float(model.predict(x)[0])
    weights = np.zeros(mol.GetNumAtoms())
    for bit, instances in out.GetBitInfoMap().items():
        x2 = x.copy()
        x2[0, bit] = 0
        delta = base - float(model.predict(x2)[0])
        for atom, radius in instances:
            env = _environment_atoms(mol, atom, radius)
            for a in env:
                weights[a] += delta / len(instances) / len(env)
    return weights


def draw_contributions(smiles: str, weights, path: str, size: tuple[int, int] = (520, 400)) -> None:
    """PNG with atoms shaded blue where they raise the prediction and orange where they lower it."""
    mol = Chem.MolFromSmiles(smiles)
    peak = float(np.max(np.abs(weights))) or 1.0
    colors, radii = {}, {}
    for i, w in enumerate(weights):
        t = min(1.0, abs(w) / peak)
        if t < 0.08:
            continue
        colors[i] = (1 - 0.7 * t, 1 - 0.4 * t, 1.0) if w > 0 else (1.0, 1 - 0.45 * t, 1 - 0.8 * t)
        radii[i] = 0.25 + 0.2 * t
    drawer = rdMolDraw2D.MolDraw2DCairo(*size)
    rdMolDraw2D.PrepareAndDrawMolecule(
        drawer, mol, highlightAtoms=list(colors), highlightAtomColors=colors, highlightAtomRadii=radii
    )
    drawer.FinishDrawing()
    with open(path, "wb") as f:
        f.write(drawer.GetDrawingText())
