import itertools

import numpy as np
import pandas as pd
import pytest

CORES = {
    "c1ccc{A}cc1{B}": 0.5,
    "c1cc{A}ncc1{B}": 0.0,
    "c1ccc2c{A}cccc2c1{B}": 1.0,
    "c1c{A}c2ccccc2[nH]1": 0.8,
    "C1CC{A}CCC1{B}": -0.8,
    "c1cc{A}sc1{B}": 0.3,
}
GROUPS = {
    "": 0.0,
    "Cl": 0.8,
    "F": 0.4,
    "OC": 0.3,
    "C(F)(F)F": 1.0,
    "N": -0.6,
    "C(=O)O": -1.1,
    "CC": 0.2,
    "O": -0.5,
}


def _build() -> pd.DataFrame:
    rows = []
    for (core, base), (a, wa), (b, wb) in itertools.product(CORES.items(), GROUPS.items(), GROUPS.items()):
        if "{B}" not in core and b:
            continue
        smi = core.format(A=f"({a})" if a else "", B=b)
        rows.append((smi, 6.0 + base + wa + wb))
    df = pd.DataFrame(rows, columns=["smiles", "y_true"]).drop_duplicates("smiles").reset_index(drop=True)
    rng = np.random.default_rng(0)
    df["y"] = df["y_true"] + rng.normal(0, 0.15, len(df))
    return df


@pytest.fixture(scope="session")
def synthetic() -> pd.DataFrame:
    """Structures whose activity is an additive function of ring core and substituents, plus noise: real signal."""
    return _build()
