"""scripts/invites.py against real files: outcomes are read back from the file and judged with the app's own parser."""

import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from backend.accounts import config as cfgmod
from backend.accounts.config import AccountsConfig, invite_entries, signup_allowed

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("invites_cli", ROOT / "scripts" / "invites.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)


def run(path, *args):
    return cli.main(["--file", str(path), *args])


def app_entries(path):
    """What the real app loads from the file (bypasses the signature cache by using a fresh path state)."""
    return invite_entries(AccountsConfig(signup_mode="allowlist", invite_allowlist_file=str(path)))


@pytest.fixture
def f(tmp_path):
    p = tmp_path / "invites.txt"
    p.write_text(
        "# beta cohort 1\ncarol@example.org  # invited by dave@example.net\n\nalice@example.org, bob@example.org\n",
        encoding="utf-8",
    )
    return p


def test_list_prints_what_the_app_loads(f, capsys):
    assert run(f, "list") == 0
    assert capsys.readouterr().out.split() == ["alice@example.org", "bob@example.org", "carol@example.org"]
    assert "dave@example.net" not in app_entries(f)  # the comment is not an invite
    assert run(f, "list", "--inline") == 0
    assert capsys.readouterr().out.strip() == "alice@example.org,bob@example.org,carol@example.org"


def test_add_appends_normalised_keeps_comments_and_the_app_sees_it(f):
    before = f.read_text()
    assert run(f, "add", "  Eve@Example.ORG ", "ｆｒａｎｋ@example.org") == 0  # fullwidth letters: NFKC
    after = f.read_text()
    assert after.startswith(before)
    assert after.endswith("eve@example.org\nfrank@example.org\n")
    assert app_entries(f) >= {"eve@example.org", "frank@example.org", "carol@example.org"}


def test_add_creates_a_missing_file_privately_and_adds_newline_when_missing(tmp_path):
    p = tmp_path / "new.txt"
    assert run(p, "add", "a@example.org") == 0
    assert p.read_text() == "a@example.org\n" and stat.S_IMODE(p.stat().st_mode) == 0o600
    p.write_text("b@example.org")  # no trailing newline
    assert run(p, "add", "c@example.org") == 0
    assert p.read_text() == "b@example.org\nc@example.org\n"


def test_add_refuses_duplicates_case_insensitively_and_changes_nothing(f, capsys):
    before = f.read_bytes()
    assert run(f, "add", "new@example.org", "ALICE@example.org") == 1  # one duplicate poisons the whole call
    assert f.read_bytes() == before
    assert run(f, "add", "x@example.org", "X@example.org") == 1
    assert f.read_bytes() == before
    assert "alice" not in capsys.readouterr().err.lower()  # never echoes addresses


@pytest.mark.parametrize(
    "bad",
    [
        "*@example.org",
        "@example.org",
        "example.org",
        "a b@example.org",
        "a,b@example.org",
        "",
        "a@b",
    ],
)
def test_add_refuses_what_the_app_would_ignore_or_signup_would_reject(f, bad):
    before = f.read_bytes()
    assert run(f, "add", bad) == 1
    assert f.read_bytes() == before


def test_remove_drops_the_line_and_its_trailing_comment_but_keeps_other_comments(f):
    assert run(f, "remove", "CAROL@example.org") == 0
    text = f.read_text()
    assert "carol" not in text and "dave@example.net" not in text  # trailing comment belonged to carol's line
    assert "# beta cohort 1" in text and "alice@example.org, bob@example.org" in text
    assert app_entries(f) == {"alice@example.org", "bob@example.org"}


def test_remove_one_of_several_on_a_line_keeps_the_rest_and_the_comment(tmp_path):
    p = tmp_path / "i.txt"
    p.write_text("a@example.org; b@example.org  # pair\r\nc@example.org\r\n")
    assert run(p, "remove", "a@example.org") == 0
    assert p.read_bytes() == b"b@example.org # pair\r\nc@example.org\r\n"


def test_remove_unknown_changes_nothing(f):
    before = f.read_bytes()
    assert run(f, "remove", "alice@example.org", "nobody@example.org") == 1
    assert f.read_bytes() == before


def test_bom_is_preserved_by_writes_and_flagged_by_validate(tmp_path, capsys):
    p = tmp_path / "i.txt"
    p.write_bytes(b"\xef\xbb\xbfa@example.org\n")
    assert run(p, "add", "b@example.org") == 0
    assert p.read_bytes() == b"\xef\xbb\xbfa@example.org\nb@example.org\n"
    assert app_entries(p) == {"a@example.org", "b@example.org"}  # the first entry still matches
    capsys.readouterr()
    assert run(p, "validate") == 0
    out = capsys.readouterr().out
    assert "BOM" in out and "a@example.org" not in out
    assert run(p, "validate", "--strict") == 1


def test_write_is_atomic_no_temp_files_left_and_mode_kept(f):
    os.chmod(f, 0o640)
    ino = f.stat().st_ino
    assert run(f, "add", "z@example.org") == 0
    assert stat.S_IMODE(f.stat().st_mode) == 0o640
    assert [p.name for p in f.parent.iterdir()] == [f.name]
    assert f.stat().st_ino != ino  # replaced by rename, never rewritten in place


def test_failed_write_leaves_the_original_and_no_temp_file(f, monkeypatch):
    before = f.read_bytes()

    def boom(src, dst):
        raise OSError("disk")

    monkeypatch.setattr(cli.os, "replace", boom)
    with pytest.raises(OSError):
        run(f, "add", "z@example.org")
    assert f.read_bytes() == before and [p.name for p in f.parent.iterdir()] == [f.name]


def test_refuses_to_touch_a_non_utf8_or_oversized_file(tmp_path, capsys):
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"a@example.org\n\xff\xfe\n")
    big = tmp_path / "big.txt"
    big.write_bytes(b"a@example.org\n" + b"# pad\n" * 200_000)
    for p in (bad, big):
        before = p.read_bytes()
        assert run(p, "add", "z@example.org") == 1 and p.read_bytes() == before
        assert run(p, "remove", "a@example.org") == 1 and p.read_bytes() == before
        assert run(p, "list") == 1
    capsys.readouterr()
    assert run(bad, "validate") == 1 and "UTF-8" in capsys.readouterr().out
    assert run(big, "validate") == 1 and "exceeds" in capsys.readouterr().out
    assert app_entries(bad) == frozenset() and app_entries(big) == frozenset()  # the app agrees: fail closed


def test_add_that_would_grow_past_the_cap_is_refused(tmp_path):
    p = tmp_path / "near.txt"
    p.write_bytes(b"# " + b"x" * (cfgmod.INVITE_FILE_MAX_BYTES - 5) + b"\n")
    before = p.read_bytes()
    assert run(p, "add", "z@example.org") == 1 and p.read_bytes() == before


def test_validate_reports_problems_by_line_without_addresses(tmp_path, capsys):
    p = tmp_path / "i.txt"
    p.write_text(
        "# comment\na@example.org\nA@EXAMPLE.ORG\n*@example.org\n@example.org\nnotanemail\nb@c  # trailing\n\nok@example.org\n"
    )
    assert run(p, "validate") == 1
    out = capsys.readouterr().out
    assert "line 3: duplicate of line 2" in out
    for n in (4, 5, 6):
        assert f"line {n}: malformed" in out
    assert "line 7:" in out  # 'b@c' passes the app's filter but sign-up rejects it
    assert "1 comment lines" in out and "1 lines with a trailing comment" in out and "1 blank lines" in out
    assert "example.org" not in out and "b@c" not in out


def test_validate_clean_file_and_missing_file(f, tmp_path, capsys):
    assert run(f, "validate") == 0 and "OK" in capsys.readouterr().out
    assert run(tmp_path / "nope.txt", "validate") == 1
    assert (
        run(tmp_path / "nope.txt", "check", "a@example.org") == 1
    )  # missing file: nobody admitted (fail closed)


@pytest.mark.parametrize(
    "probe",
    [
        "alice@example.org",
        "ALICE@Example.ORG",
        "  alice@example.org  ",
        "ａｌｉｃｅ@ｅｘａｍｐｌｅ.ｏｒｇ",  # fullwidth: NFKC folds to the listed ASCII address
        "alice+beta@example.org",  # plus addressing is NOT folded: a different address
        "alice@sub.example.org",
        "bob@example.org",
        "bob+x@example.org",
        "x@wild.example",
        "anyone@domain.example",
        "star@star.example",
        "carol@example.org",
        "dave@example.net",  # only named in a comment
        "not an email",
        "a@b",
        "",
    ],
)
def test_check_agrees_with_signup_allowed(tmp_path, capsys, probe):
    p = tmp_path / "i.txt"
    p.write_text(
        "alice@example.org\nBOB+X@example.org\n*@wild.example\n@domain.example\nstar@*.example\n"
        "carol@example.org # invited by dave@example.net\n"
    )
    cfg = AccountsConfig(signup_mode="allowlist", invite_allowlist="", invite_allowlist_file=str(p))
    # what the sign-up route does before it consults the allowlist: normalise and validate (422 otherwise)
    from backend.accounts.router import _norm_email

    try:
        expected = signup_allowed(cfg, _norm_email(probe))
    except ValueError:
        expected = False
    rc = run(p, "check", probe)
    out = capsys.readouterr().out
    assert (rc == 0) is expected
    assert out.startswith("ADMITTED" if expected else "NOT ADMITTED")
    assert probe.strip() not in out or probe.strip() == ""  # the address is not echoed back


def test_check_known_outcomes(tmp_path):
    p = tmp_path / "i.txt"
    p.write_text("alice@example.org\nBOB+X@example.org\n*@wild.example\n@domain.example\n")
    assert run(p, "check", "ＡＬＩＣＥ@example.org") == 0
    assert run(p, "check", "bob+x@example.org") == 0
    assert run(p, "check", "bob@example.org") == 1  # no plus folding either way
    assert run(p, "check", "alice+beta@example.org") == 1
    assert run(p, "check", "x@wild.example") == 1  # wildcard and domain entries match nothing
    assert run(p, "check", "x@domain.example") == 1


def test_check_sees_an_edit_made_by_add_in_the_same_process(f):
    assert run(f, "check", "late@example.org") == 1
    assert run(f, "add", "late@example.org") == 0
    assert run(f, "check", "late@example.org") == 0
    assert run(f, "remove", "late@example.org") == 0
    assert run(f, "check", "late@example.org") == 1


def test_file_defaults_to_the_environment_variable_and_usage_errors_exit_2(f, monkeypatch):
    monkeypatch.setenv("METIS_INVITE_ALLOWLIST_FILE", str(f))
    assert cli.main(["check", "alice@example.org"]) == 0
    monkeypatch.delenv("METIS_INVITE_ALLOWLIST_FILE")
    with pytest.raises(SystemExit) as e:
        cli.main(["list"])
    assert e.value.code == 2


def test_runs_as_a_script_and_opens_no_sockets(f):
    code = (
        "import socket,runpy,sys;"
        "socket.socket.connect=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('network'));"
        f"sys.argv=['invites.py','--file',{str(f)!r},'check','alice@example.org'];"
        f"runpy.run_path({str(ROOT / 'scripts' / 'invites.py')!r},run_name='__main__')"
    )
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=f.parent, timeout=120
    )
    assert r.returncode == 0 and r.stdout.startswith("ADMITTED"), r.stderr
