"""Shared helpers for the QSAR backend tests (pure standard library, so the API-side tests run without RDKit)."""

from __future__ import annotations

import base64
import csv
import io
import itertools
import random
from uuid import uuid4

from backend.schemas.interfaces import UserCtx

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


def synthetic_rows(noise: float = 0.15, seed: int = 0) -> list[tuple[str, float]]:
    """(smiles, pActivity): additive ring-core and substituent contributions plus noise, so a model can learn it."""
    rng = random.Random(seed)  # noqa: S311 - test data, not security
    seen, rows = set(), []
    for (core, base), (a, wa), (b, wb) in itertools.product(CORES.items(), GROUPS.items(), GROUPS.items()):
        if "{B}" not in core and b:
            continue
        smi = core.format(A=f"({a})" if a else "", B=b)
        if smi not in seen:
            seen.add(smi)
            rows.append((smi, 6.0 + base + wa + wb + rng.gauss(0, noise)))
    return rows


def csv_text(rows, unit: str = "nM", extra_cols: bool = True) -> str:
    """CSV with the pActivity converted to concentrations in `unit`, plus unrelated columns that must be dropped."""
    scale = {"nM": 1e9, "uM": 1e6, "raw": 1.0}[unit]
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["compound", "SMILES", "IC50", "note"] if extra_cols else ["SMILES", "IC50"])
    for i, (smi, p) in enumerate(rows):
        v = 10 ** (-p) * scale if unit != "raw" else p
        w.writerow([f"c{i}", smi, f"{v:.6g}", "secret note"] if extra_cols else [smi, f"{v:.6g}"])
    return out.getvalue()


def b64(text: str | bytes) -> str:
    return base64.b64encode(text.encode() if isinstance(text, str) else text).decode()


def csv_body(rows=None, **over) -> dict:
    body = {
        "source": "csv",
        "csv_b64": b64(csv_text(rows if rows is not None else synthetic_rows())),
        "smiles_col": "SMILES",
        "value_col": "IC50",
        "value_unit": "nM",
        "log_transform": True,
        "preset": "fast",
        "split": "scaffold",
    }
    body.update(over)
    return body


def user() -> UserCtx:
    return UserCtx(id=uuid4(), tier="free", email_verified=True)
