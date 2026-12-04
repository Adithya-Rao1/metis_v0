"""Train/test splits that avoid leaking close analogs: by Bemis-Murcko scaffold, by structural cluster, or random."""

from __future__ import annotations

import numpy as np
from rdkit import Chem, DataStructs
from rdkit.Chem import rdFingerprintGenerator as rfg
from rdkit.Chem.Scaffolds import MurckoScaffold
from rdkit.ML.Cluster import Butina
from sklearn.model_selection import GroupKFold


def scaffold_of(smiles: str) -> str:
    return MurckoScaffold.MurckoScaffoldSmiles(mol=Chem.MolFromSmiles(smiles), includeChirality=False)


def scaffold_groups(smiles) -> np.ndarray:
    scaf = [scaffold_of(s) for s in smiles]
    ids = {s: i for i, s in enumerate(dict.fromkeys(scaf))}
    return np.array([ids[s] for s in scaf])


def cluster_groups(smiles, threshold: float = 0.4) -> np.ndarray:
    """Butina clusters on Tanimoto distance (1 - similarity); members of a cluster are closer than `threshold`."""
    gen = rfg.GetMorganGenerator(radius=2, fpSize=2048)
    fps = [gen.GetFingerprint(Chem.MolFromSmiles(s)) for s in smiles]
    dists = []
    for i in range(1, len(fps)):
        dists.extend(1 - np.array(DataStructs.BulkTanimotoSimilarity(fps[i], fps[:i])))
    groups = np.zeros(len(fps), dtype=int)
    for gid, members in enumerate(Butina.ClusterData(dists, len(fps), threshold, isDistData=True)):
        groups[list(members)] = gid
    return groups


def group_split(groups, test_frac: float = 0.2, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Whole groups go to train or test. Groups too big to fit the test set go to train; the rest are shuffled."""
    groups = np.asarray(groups)
    n_test = int(round(len(groups) * test_frac))
    labels, counts = np.unique(groups, return_counts=True)
    big = [g for g, c in zip(labels, counts, strict=True) if c > n_test / 2]
    rest = [g for g in labels if g not in big]
    np.random.default_rng(seed).shuffle(rest)
    test_groups, size = [], 0
    for g in rest:
        c = int((groups == g).sum())
        if size + c <= n_test:
            test_groups.append(g)
            size += c
    if not test_groups:
        if len(labels) < 2:
            raise ValueError("need at least two groups to split")
        test_groups = [labels[np.argmin(counts)]]
    test = np.isin(groups, test_groups)
    return np.where(~test)[0], np.where(test)[0]


def random_split(n: int, test_frac: float = 0.2, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    idx = np.random.default_rng(seed).permutation(n)
    k = int(round(n * test_frac))
    return np.sort(idx[k:]), np.sort(idx[:k])


def scaffold_split(smiles, test_frac: float = 0.2, seed: int = 0):
    return group_split(scaffold_groups(smiles), test_frac, seed)


def cluster_split(smiles, test_frac: float = 0.2, seed: int = 0, threshold: float = 0.4):
    return group_split(cluster_groups(smiles, threshold), test_frac, seed)


def grouped_folds(groups, n_splits: int = 5):
    return list(GroupKFold(n_splits=n_splits).split(np.zeros(len(groups)), groups=groups))
