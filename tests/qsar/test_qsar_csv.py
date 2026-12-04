"""Upload validation: every cap is enforced BEFORE a job folder exists, with fixed messages that never echo content."""

from __future__ import annotations

import csv
import io

import pytest
from qsar_support import b64, csv_text, synthetic_rows

from backend.qsar import csvcheck, limits
from backend.qsar.errors import QsarError

ROWS = synthetic_rows()


def _ok(text=None, sc="SMILES", vc="IC50"):
    return csvcheck.validate(b64(text if text is not None else csv_text(ROWS)), sc, vc)


def _refused(text, code, status=None, sc="SMILES", vc="IC50", raw=False):
    with pytest.raises(QsarError) as e:
        csvcheck.validate(text if raw else b64(text), sc, vc)
    assert e.value.code == code and (status is None or e.value.status == status)
    return e.value


def test_a_good_file_is_reduced_to_the_two_chosen_columns():
    staged = _ok().decode()
    rows = list(csv.reader(io.StringIO(staged)))
    assert rows[0] == ["smiles", "value"] and len(rows) == len(ROWS) + 1
    assert "secret note" not in staged and "compound" not in staged and "c0" not in staged


def test_the_largest_accepted_file_fits_the_json_body_cap():
    # the base64 body must stay below the 2 MiB app and proxy cap for /api JSON bodies
    assert limits.MAX_CSV_BYTES * 4 // 3 + 4096 < 2 * 1024 * 1024


def test_bytes_cap():
    big = "SMILES,IC50\n" + ("C" * 50 + ",1\n") * 40_000
    assert len(big) > limits.MAX_CSV_BYTES
    _refused(big, "too_large", 413)


def test_rows_cap():
    text = "SMILES,IC50\n" + "CCOc1ccccc1,5\n" * (limits.MAX_ROWS + 1)
    assert len(text) < limits.MAX_CSV_BYTES
    _refused(text, "too_large", 413)
    _ok("SMILES,IC50\n" + "CCOc1ccccc1,5\n" * limits.MAX_ROWS)  # exactly at the cap is fine


def test_columns_cap():
    header = ",".join(f"c{i}" for i in range(limits.MAX_COLS + 1))
    _refused(
        header + "\n" + ",".join("1" for _ in range(limits.MAX_COLS + 1)), "too_large", 413, sc="c0", vc="c1"
    )


def test_smiles_length_cap_and_cell_cap():
    ok_rows = "".join(f"CCO{i},5\n" for i in range(60))
    _refused("SMILES,IC50\n" + "C" * (limits.MAX_SMILES_LEN + 1) + ",5\n" + ok_rows, "too_large", 413)
    _refused("SMILES,IC50,note\nCCO,5," + "x" * (limits.MAX_CELL_LEN + 1) + "\n", "too_large", 413, vc="IC50")


def test_header_problems():
    _refused("SMILES,IC50\n" + "CCO,5\n" * 60, "bad_csv", sc="nope")  # column missing
    _refused("SMILES,SMILES\nCCO,5\n", "bad_csv", sc="SMILES", vc="IC50")
    _refused("SMILES,IC50,IC50\nCCO,5,6\n", "bad_csv")  # a chosen name that appears twice
    _refused("SMILES,IC50\nCCO,5\n", "bad_csv", sc="IC50", vc="IC50")
    err = _refused("x" * (limits.MAX_COLNAME_LEN + 1) + ",SMILES,IC50\n1,CCO,5\n", "bad_csv")
    assert "header" in err.message
    _refused("SMILES,IC50\nCCO,5\n", "bad_csv", sc="", vc="IC50")


def test_not_text_or_not_base64():
    _refused("not base64 !!", "bad_csv", raw=True)
    _refused("", "bad_csv", raw=True)
    _refused(b"SMILES,IC50\nCC\x00O,5\n" * 3, "bad_csv")
    _refused(b"SMILES,IC50\n\xff\xfe,5\n", "bad_csv")
    # a pickle (what a hostile model.joblib upload would look like) is bytes, not a CSV: refused, never loaded
    import pickle

    _refused(pickle.dumps({"a": 1}), "bad_csv")


def test_ragged_rows_and_unusable_tables_are_refused():
    _refused("SMILES,IC50\nCCO,5,6\n" + "CCO,5\n" * 60, "bad_csv")
    _refused("SMILES,IC50\n" + "CCO,abc\n" * 100, "bad_csv")  # nothing numeric
    _refused("SMILES,IC50\n" + "CCO,5\n" * (limits.MIN_STRUCTURES - 1), "bad_csv")  # too few usable rows
    _refused("SMILES,IC50\n" + ",5\n" * 100, "bad_csv")  # no SMILES
    _refused("SMILES,IC50\n" + "CCO,nan\n" * 100, "bad_csv")  # non-finite values do not count


def test_smiles_with_control_characters_are_refused():
    text = "SMILES,IC50\n" + '"CC\nO",5\n' + "CCO,5\n" * 60
    _refused(text, "bad_csv")


def test_messages_never_echo_the_input():
    sentinel = "ZZ-SENTINEL-" + "Q" * 5
    for text, sc, vc in (
        (f"{sentinel},IC50\nCCO,5\n", sentinel, "IC50"),
        (f"SMILES,IC50\n{sentinel},abc\n" * 80, "SMILES", "IC50"),
        (f"SMILES,{sentinel}\nCCO,5,6\n", "SMILES", sentinel),
    ):
        err = _refused(text, "bad_csv", sc=sc, vc=vc)
        assert sentinel not in err.message


def test_utf8_bom_is_accepted():
    assert _ok("﻿" + csv_text(ROWS))
