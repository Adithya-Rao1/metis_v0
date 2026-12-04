"""Fingerprints and descriptors. A Featurizer is fitted on training structures only, so test data never shapes it."""

from __future__ import annotations

import numpy as np
from rdkit import Chem, RDLogger
from rdkit.Chem import MACCSkeys
from rdkit.Chem import rdFingerprintGenerator as rfg
from rdkit.Chem.Descriptors import CalcMolDescriptors

RDLogger.DisableLog("rdApp.*")
KINDS = ("morgan", "maccs", "rdkit2d", "morgan+rdkit2d")
CLIP = 1e6


def to_mols(smiles) -> list:
    mols = [Chem.MolFromSmiles(s) for s in smiles]
    if any(m is None for m in mols):
        raise ValueError("a SMILES could not be parsed; run curate first")
    return mols


class Featurizer:
    def __init__(self, kind: str = "morgan", radius: int = 2, n_bits: int = 2048, counts: bool = True) -> None:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        self.kind, self.radius, self.n_bits, self.counts = kind, radius, n_bits, counts
        self.desc_names: list[str] = []
        self.desc_median = np.array([])

    def _generator(self):
        return rfg.GetMorganGenerator(radius=self.radius, fpSize=self.n_bits)

    def _morgan(self, mols) -> np.ndarray:
        gen = self._generator()
        fn = gen.GetCountFingerprintAsNumPy if self.counts else gen.GetFingerprintAsNumPy
        return np.array([fn(m) for m in mols], dtype=float)

    @staticmethod
    def _all_descriptors(mols) -> tuple[list[str], np.ndarray]:
        rows = [CalcMolDescriptors(m) for m in mols]
        names = list(rows[0])
        return names, np.array([[r[n] for n in names] for r in rows], dtype=float)

    def fit(self, smiles) -> Featurizer:
        if "rdkit2d" in self.kind:
            names, x = self._all_descriptors(to_mols(smiles))
            x = np.where(np.isfinite(x) & (np.abs(x) < CLIP), x, np.nan)
            keep = np.isfinite(x).all(axis=0) & (np.nanstd(x, axis=0) > 0)
            self.desc_names = [n for n, k in zip(names, keep, strict=True) if k]
            self.desc_median = np.nanmedian(x[:, keep], axis=0)
            self._keep = keep
        return self

    def transform(self, smiles) -> np.ndarray:
        mols = to_mols(smiles)
        parts = []
        if self.kind.startswith("morgan"):
            parts.append(self._morgan(mols))
        if self.kind == "maccs":
            parts.append(np.array([list(MACCSkeys.GenMACCSKeys(m)) for m in mols], dtype=float))
        if "rdkit2d" in self.kind:
            _, x = self._all_descriptors(mols)
            x = x[:, self._keep]
            bad = ~np.isfinite(x) | (np.abs(x) >= CLIP)
            parts.append(np.where(bad, np.broadcast_to(self.desc_median, x.shape), x))
        return np.hstack(parts)

    def fit_transform(self, smiles) -> np.ndarray:
        return self.fit(smiles).transform(smiles)

    @property
    def names(self) -> list[str]:
        out: list[str] = []
        if self.kind.startswith("morgan"):
            out += [f"morgan_{i}" for i in range(self.n_bits)]
        if self.kind == "maccs":
            out += [f"maccs_{i}" for i in range(167)]
        return out + list(self.desc_names)
