"""Applicability domain: how close a query is to the training structures (mean Tanimoto to its k nearest neighbors)."""

from __future__ import annotations

import numpy as np
from rdkit import Chem, DataStructs
from rdkit.Chem import rdFingerprintGenerator as rfg


class ApplicabilityDomain:
    def __init__(self, k: int = 3, percentile: float = 5.0) -> None:
        self.k, self.percentile = k, percentile
        self.threshold = float("nan")

    @staticmethod
    def _fps(smiles) -> list:
        gen = rfg.GetMorganGenerator(radius=2, fpSize=2048)
        return [gen.GetFingerprint(Chem.MolFromSmiles(s)) for s in smiles]

    def _score(self, fp, skip: int | None = None) -> float:
        sims = np.array(DataStructs.BulkTanimotoSimilarity(fp, self.train_fps))
        if skip is not None:
            sims = np.delete(sims, skip)
        return float(np.sort(sims)[::-1][: self.k].mean())

    def fit(self, smiles) -> ApplicabilityDomain:
        self.train_smiles = list(smiles)
        self.train_fps = self._fps(smiles)
        loo = [self._score(fp, skip=i) for i, fp in enumerate(self.train_fps)]
        self.threshold = float(np.percentile(loo, self.percentile))
        return self

    def similarities(self, smiles: str) -> np.ndarray:
        """Tanimoto similarity of one structure to every training structure."""
        return np.array(DataStructs.BulkTanimotoSimilarity(self._fps([smiles])[0], self.train_fps))

    def similarity(self, smiles) -> np.ndarray:
        return np.array([self._score(fp) for fp in self._fps(smiles)])

    def inside(self, smiles) -> np.ndarray:
        return self.similarity(smiles) >= self.threshold
