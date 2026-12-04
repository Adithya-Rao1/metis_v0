"""Validate an uploaded CSV with the standard library only, BEFORE a job folder exists: a rejected request leaves
nothing on disk and uses no quota. The file is text; it is never deserialised, executed or handed to a parser that
can load objects. Only the two chosen columns are kept (re-serialised as `smiles,value`), so the rest of the user's
table is never stored. Error messages are fixed text: they never echo cell, column or file content."""

from __future__ import annotations

import base64
import binascii
import csv
import io
import math

from .errors import QsarError
from .limits import (
    MAX_CELL_LEN,
    MAX_COLNAME_LEN,
    MAX_COLS,
    MAX_CSV_BYTES,
    MAX_ROWS,
    MAX_SMILES_LEN,
    MIN_STRUCTURES,
)


def _bad(message: str, code: str = "bad_csv", status: int = 422) -> QsarError:
    return QsarError(code, message, status)


def decode(csv_b64: str) -> str:
    try:
        raw = base64.b64decode(csv_b64 or "", validate=True)
    except (binascii.Error, ValueError):
        raise _bad("The CSV is not valid base64.") from None
    if not raw:
        raise _bad("The CSV is empty.")
    if len(raw) > MAX_CSV_BYTES:
        raise QsarError("too_large", f"The CSV is larger than {MAX_CSV_BYTES // 1000} kB.", 413)
    if b"\x00" in raw:
        raise _bad("The file is not a text CSV.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _bad("The CSV must be UTF-8 text.") from None


def _number(cell: str) -> float | None:
    try:
        v = float(cell.strip())
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def validate(csv_b64: str, smiles_col: str, value_col: str) -> bytes:
    """Check the upload and return the staged file (`smiles,value` rows, UTF-8). Raises QsarError."""
    for name in (smiles_col, value_col):
        if not (1 <= len(name) <= MAX_COLNAME_LEN):
            raise _bad("A column name is empty or too long.")
    if smiles_col == value_col:
        raise _bad("The SMILES and value columns must differ.")
    text = decode(csv_b64)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = next(reader, None)
        if not header:
            raise _bad("The CSV has no header row.")
        if len(header) > MAX_COLS:
            raise QsarError("too_large", f"The CSV has more than {MAX_COLS} columns.", 413)
        if any(len(h) > MAX_COLNAME_LEN for h in header):
            raise _bad("A column name in the header is too long.")
        counts = {h: header.count(h) for h in (smiles_col, value_col)}
        if counts[smiles_col] != 1 or counts[value_col] != 1:
            raise _bad("The SMILES and value columns must each appear exactly once in the header.")
        si, vi = header.index(smiles_col), header.index(value_col)
        out = io.StringIO(newline="")
        w = csv.writer(out, lineterminator="\n")
        w.writerow(["smiles", "value"])
        rows = usable = 0
        for row in reader:
            if not row:  # blank line
                continue
            rows += 1
            if rows > MAX_ROWS:
                raise QsarError("too_large", f"The CSV has more than {MAX_ROWS} rows.", 413)
            if len(row) != len(header):
                raise _bad("A row has a different number of columns than the header.")
            if any(len(c) > MAX_CELL_LEN for c in row):
                raise QsarError("too_large", f"A cell is longer than {MAX_CELL_LEN} characters.", 413)
            smi = row[si].strip()
            if len(smi) > MAX_SMILES_LEN:
                raise QsarError("too_large", f"A SMILES is longer than {MAX_SMILES_LEN} characters.", 413)
            if any(c in smi for c in "\r\n\t\x00"):
                raise _bad("A SMILES contains a control character.")
            w.writerow([smi, row[vi].strip()])
            if smi and _number(row[vi]) is not None:
                usable += 1
    except csv.Error:
        raise _bad("The file is not a valid CSV.") from None
    if usable < MIN_STRUCTURES:
        raise _bad(f"At least {MIN_STRUCTURES} rows with a SMILES and a numeric value are needed.")
    return out.getvalue().encode()
