"""deploy/backup/metis_backup.py against a real (pgserver) Postgres: dump, restore-verify, encrypt with a PUBLIC key,
rotate, restore from the encrypted file, and the failure paths (exit non-zero). gpg is real; `age` is a shim here
(the real age binary is not available in this environment: its command line is UNVERIFIED against the real tool)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("metis_backup_mod", ROOT / "deploy/backup/metis_backup.py")
mb = importlib.util.module_from_spec(spec)
sys.modules["metis_backup_mod"] = mb
spec.loader.exec_module(mb)


def _pgbin() -> Path:
    import pgserver

    return Path(pgserver.__file__).parent / "pginstall" / "bin"


UTC = dt.UTC


# ----------------------------------------------------------------------------------------------- pure logic
def stamps(*days: tuple[int, int, int], hour: int = 3) -> list[dt.datetime]:
    return [dt.datetime(y, m, d, hour, 0, 0, tzinfo=UTC) for y, m, d in days]


def test_select_keep_keeps_newest_per_day_and_week_and_nothing_older():
    now = dt.datetime(2026, 3, 18, 12, tzinfo=UTC)  # a Wednesday
    every_day = [dt.datetime(2026, 1, 1, 3, tzinfo=UTC) + dt.timedelta(days=i) for i in range(77)]
    keep = mb.select_keep(every_day, now, daily=7, weekly=4)
    days_kept = sorted(k.date() for k in keep)
    assert dt.date(2026, 3, 18) in days_kept and dt.date(2026, 3, 12) in days_kept  # last 7 days
    assert (
        dt.date(2026, 3, 11) not in days_kept or dt.date(2026, 3, 11).weekday() == 6
    )  # only as a weekly newest
    assert min(days_kept) >= dt.date(2026, 2, 23)  # nothing older than 4 ISO weeks (Monday 2026-02-23)
    assert len(keep) <= 7 + 4
    oldest_age = (now - min(keep)).days
    assert oldest_age < 28  # strictly inside the 30-day deletion promise with the defaults


def test_select_keep_a_gap_does_not_stretch_retention():
    now = dt.datetime(2026, 3, 18, 12, tzinfo=UTC)
    old = stamps((2026, 1, 5), (2026, 1, 6), (2026, 2, 1))
    fresh = stamps((2026, 3, 18))
    keep = mb.select_keep(old + fresh, now, daily=7, weekly=4)
    assert keep == set(
        fresh
    )  # last backup before the window is NOT kept just because it is the "previous" one


def test_select_keep_always_keeps_the_newest_even_if_outside_the_window():
    now = dt.datetime(2026, 6, 1, tzinfo=UTC)
    only = stamps((2026, 1, 1))
    assert mb.select_keep(only, now, 7, 4) == set(only)
    assert mb.select_keep([], now, 7, 4) == set()


def test_config_requires_a_key_and_refuses_long_retention(tmp_path):
    base = {"METIS_BACKUP_DATABASE_URL": "postgresql://x@h/db", "METIS_BACKUP_DIR": str(tmp_path)}
    with pytest.raises(mb.ConfigError, match="no encryption key"):
        mb.load_config(base)
    ok = {**base, "METIS_BACKUP_GPG_RECIPIENT": "ops@example.org"}
    assert mb.load_config(ok).method == "gpg"
    with pytest.raises(mb.ConfigError, match="30-day"):
        mb.load_config({**ok, "METIS_BACKUP_KEEP_WEEKLY": "5"})
    assert mb.load_config({**ok, "METIS_BACKUP_KEEP_WEEKLY": "5", "METIS_BACKUP_ALLOW_LONG_RETENTION": "1"})
    with pytest.raises(mb.ConfigError, match="not both"):
        mb.load_config({**ok, "METIS_BACKUP_AGE_RECIPIENT": "age1" + "q" * 58})
    with pytest.raises(mb.ConfigError, match="age1"):
        mb.load_config({**base, "METIS_BACKUP_AGE_RECIPIENT": "ssh-rsa AAAA"})
    with pytest.raises(mb.ConfigError, match="MD_MODE"):
        mb.load_config({**ok, "METIS_BACKUP_MD_MODE": "everything"})


def test_prune_removes_old_files_and_their_manifests_and_leaves_strangers(tmp_path):
    cfg = mb.load_config(
        {
            "METIS_BACKUP_DATABASE_URL": "x",
            "METIS_BACKUP_DIR": str(tmp_path),
            "METIS_BACKUP_GPG_RECIPIENT": "ops@example.org",
        }
    )
    now = dt.datetime.now(UTC)
    names = []
    for kind, ext in (("db", "dump"), ("md", "tar.gz")):
        for age_days in (0, 1, 40, 41):
            ts = (now - dt.timedelta(days=age_days)).strftime("%Y%m%dT%H%M%SZ")
            f = tmp_path / f"metis-{kind}-{ts}.{ext}.gpg"
            f.write_bytes(b"x")
            (tmp_path / f"metis-{kind}-{ts}.json").write_text("{}")
            names.append(f.name)
    (tmp_path / "notes.txt").write_text("keep me")
    removed = mb.prune(cfg, now)
    assert len(removed) == 4 and all(any(s in r for s in ("-db-", "-md-")) for r in removed)
    assert (tmp_path / "notes.txt").exists()
    left = sorted(p.name for p in tmp_path.iterdir())
    assert sum(n.endswith(".gpg") for n in left) == 4 and sum(n.endswith(".json") for n in left) == 4


# ------------------------------------------------------------------------------------------------- live Postgres
@pytest.fixture(scope="module")
def backup_role(pg):
    env = {
        **os.environ,
        "METIS_APP_DB_PASSWORD": "app-pw",
        "METIS_BACKUP_DB_PASSWORD": "backup-pw",
        "METIS_ADMIN_DSN": pg,
        "PSQL": str(_pgbin() / "psql"),
    }
    subprocess.run(["sh", str(ROOT / "deploy/ops/provision-db-roles.sh")], env=env, check=True)  # noqa: S603, S607
    return make_conninfo(pg, user="metis_backup")


@pytest.fixture(scope="module")
def seeded(pg, backup_role):
    with psycopg.connect(pg, autocommit=True) as c:
        c.execute("TRUNCATE app_user CASCADE")
        for i in range(3):
            uid = c.execute(
                "INSERT INTO app_user (email_lower, password_hash) VALUES (%s, %s) RETURNING id",
                (f"u{i}@example.org", "$2b$04$" + "a" * 53),
            ).fetchone()[0]
            pid = c.execute(
                "INSERT INTO project (owner_id, name) VALUES (%s, %s) RETURNING id", (uid, f"p{i}")
            ).fetchone()[0]
            c.execute(
                "INSERT INTO compound (owner_id, project_id, smiles, canonical_smiles) VALUES (%s,%s,%s,%s)",
                (uid, pid, "CCO", "CCO"),
            )
    return pg


@pytest.fixture(scope="module")
def gpg_keys():
    import tempfile

    home = Path(
        tempfile.mkdtemp(prefix="gh", dir="/tmp")
    )  # short path: gpg-agent sockets have a length limit
    os.chmod(home, 0o700)
    env = {**os.environ, "GNUPGHOME": str(home)}
    gpg = shutil.which("gpg")
    if not gpg:
        pytest.skip("gpg not installed")
    subprocess.run(  # noqa: S603
        [
            gpg,
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            "--quick-gen-key",
            "backup-test@example.org",
            "default",
            "default",
            "never",
        ],
        env=env,
        check=True,
        capture_output=True,
    )
    pub, sec = home / "pub.asc", home / "sec.asc"
    subprocess.run(  # noqa: S603
        [gpg, "--batch", "--armor", "--export", "-o", str(pub), "backup-test@example.org"],
        env=env,
        check=True,
    )  # noqa: S603
    subprocess.run(  # noqa: S603
        [
            gpg,
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            "--armor",
            "--export-secret-keys",
            "-o",
            str(sec),
            "backup-test@example.org",
        ],
        env=env,
        check=True,
    )
    yield pub, sec
    subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=env, check=False, capture_output=True)  # noqa: S603, S607
    shutil.rmtree(home, ignore_errors=True)


def make_env(tmp_path, backup_role, pub, **over):
    bd = tmp_path / "backups"
    md = tmp_path / "md"
    md.mkdir(exist_ok=True)
    env = {
        "METIS_BACKUP_DATABASE_URL": backup_role,
        "METIS_BACKUP_DIR": str(bd),
        "METIS_MD_ROOT": str(md),
        "METIS_BACKUP_GPG_PUBKEY_FILE": str(pub),
        "PG_DUMP": str(_pgbin() / "pg_dump"),
        "PG_RESTORE": str(_pgbin() / "pg_restore"),
    }
    env.update(over)
    return env


def run_backup(env: dict[str, str]) -> int:
    old = os.environ.copy()
    os.environ.update(env)
    try:
        return mb.main(["backup"])
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_backup_verifies_encrypts_leaves_no_plaintext_and_restores(
    tmp_path, seeded, backup_role, gpg_keys, pg
):
    pub, sec = gpg_keys
    md = tmp_path / "md"
    job = md / ("a" * 32) / ("b" * 32)
    job.mkdir(parents=True)
    (job / "meta.json").write_text('{"state": "done"}')
    (job / "big.xtc").write_bytes(b"\0" * 6_000_000)
    outside = tmp_path / "secret.txt"
    outside.write_text("must not be archived")
    (job / "link").symlink_to(outside)
    env = make_env(tmp_path, backup_role, pub)

    assert run_backup(env) == 0
    bd = tmp_path / "backups"
    files = sorted(p.name for p in bd.iterdir())
    db_file = next(f for f in files if f.endswith(".dump.gpg"))
    md_file = next(f for f in files if f.endswith(".tar.gz.gpg"))
    status = json.loads((bd / "last_backup.json").read_text())
    assert status["ok"] is True and db_file in status["files"]
    assert not any(n.endswith((".dump", ".tar.gz")) for n in files)  # no plaintext artifact
    assert not list((bd / ".tmp").rglob("*.dump")) and not list(
        (bd / ".tmp").glob("run-*")
    )  # temp dir removed
    assert (bd / db_file).read_bytes()[:1] != b"P"  # not a plain pg_dump ("PGDMP")
    assert b"PGDMP" not in (bd / db_file).read_bytes()[:64]
    manifest = json.loads((bd / (db_file.split(".")[0] + ".json")).read_text())
    assert (
        manifest["verified_restore"] is True and manifest["stats"]["tables"]["public.app_user"]["rows"] == 3
    )
    mm = json.loads((bd / (md_file.split(".")[0] + ".json")).read_text())
    assert (
        mm["files"] == 1 and mm["left_out_large"] == 1
    )  # meta.json only: the 6 MB file and the symlink are out

    # restore drill: decrypt with the PRIVATE key (not on the server) into a fresh database, owners kept, manifest checked
    with psycopg.connect(pg, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS restore_drill")
        c.execute("CREATE DATABASE restore_drill")
    target = make_conninfo(pg, dbname="restore_drill")
    old = os.environ.copy()
    os.environ.update({"PG_RESTORE": str(_pgbin() / "pg_restore")})
    try:
        rc = mb.main(["restore", "--file", str(bd / db_file), "--identity", str(sec), "--target-url", target])
    finally:
        os.environ.clear()
        os.environ.update(old)
    assert rc == 0
    with psycopg.connect(target) as c:
        assert c.execute("SELECT count(*) FROM app_user").fetchone()[0] == 3
        # ownership of SECURITY DEFINER functions survived (a --no-owner restore would hand them to the superuser)
        owner = c.execute(
            "SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE proname = 'rate_limit_hit'"
        ).fetchone()[0]
        assert owner == "metis_auth"
    with psycopg.connect(pg, autocommit=True) as c:
        c.execute("DROP DATABASE restore_drill")


def test_a_restore_that_differs_from_the_source_fails_the_run_and_writes_nothing(
    tmp_path, seeded, backup_role, gpg_keys
):
    pub, _ = gpg_keys
    wrapper = tmp_path / "bad_restore.py"
    wrapper.write_text(
        f"#!{sys.executable}\nimport os, subprocess, sys\n"
        f"r = subprocess.run([{str(_pgbin() / 'pg_restore')!r}] + sys.argv[1:])\n"
        "import psycopg\n"
        "db = sys.argv[sys.argv.index('--dbname') + 1]\n"
        "with psycopg.connect(dbname=db, host=os.environ['PGHOST'], user=os.environ.get('PGUSER'), autocommit=True) as c:\n"
        "    c.execute('DELETE FROM project')\n"
        "sys.exit(r.returncode)\n"
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    env = make_env(tmp_path, backup_role, pub, PG_RESTORE=str(wrapper))
    assert run_backup(env) == 1
    bd = tmp_path / "backups"
    assert [p for p in bd.iterdir() if p.name.startswith("metis-db-")] == []  # nothing encrypted or kept
    status = json.loads((bd / "last_backup.json").read_text())
    assert (
        status["ok"] is False
        and "verification FAILED" in status["error"]
        and "public.project" in status["error"]
    )
    with psycopg.connect(backup_role) as c:  # the scratch database was dropped
        assert (
            c.execute("SELECT count(*) FROM pg_database WHERE datname LIKE 'metis_verify_%%'").fetchone()[0]
            == 0
        )


def test_unreachable_database_exits_non_zero_and_marks_status(tmp_path, gpg_keys):
    pub, _ = gpg_keys
    env = make_env(tmp_path, "host=127.0.0.1 port=1 user=x dbname=y connect_timeout=2", pub)
    assert run_backup(env) == 1
    assert json.loads((tmp_path / "backups/last_backup.json").read_text())["ok"] is False


def test_missing_key_is_a_configuration_error_exit_2(tmp_path, backup_role):
    old = os.environ.copy()
    for k in list(os.environ):
        if k.startswith("METIS_BACKUP_"):
            del os.environ[k]
    os.environ.update({"METIS_BACKUP_DATABASE_URL": backup_role, "METIS_BACKUP_DIR": str(tmp_path)})
    try:
        assert mb.main(["backup"]) == 2
    finally:
        os.environ.clear()
        os.environ.update(old)
    assert list(tmp_path.iterdir()) == []  # nothing was written


def test_age_command_line_with_a_shim(tmp_path, seeded, backup_role):
    """Plumbing only: a shim stands in for `age` (header + payload). The real age CLI could not be run here."""
    shim = tmp_path / "age"
    shim.write_text(
        f"#!{sys.executable}\nimport sys\na = sys.argv[1:]\n"
        "if a[0] == '-r':\n"
        "    assert a[1].startswith('age1')\n"
        "    out = a[a.index('-o') + 1]; src = a[-1]\n"
        "    open(out, 'wb').write(b'age-encryption.org/v1\\n' + open(src, 'rb').read())\n"
        "else:\n"
        "    out = a[a.index('-o') + 1]; src = a[-1]\n"
        "    open(out, 'wb').write(open(src, 'rb').read()[len(b'age-encryption.org/v1\\n'):])\n"
    )
    shim.chmod(0o755)
    env = make_env(tmp_path, backup_role, tmp_path / "unused", AGE=str(shim), METIS_BACKUP_MD_MODE="none")
    del env["METIS_BACKUP_GPG_PUBKEY_FILE"]
    env["METIS_BACKUP_AGE_RECIPIENT"] = "age1" + "q" * 58
    assert run_backup(env) == 0
    f = next(p for p in (tmp_path / "backups").iterdir() if p.name.endswith(".dump.age"))
    assert f.read_bytes().startswith(b"age-encryption.org/v1")
    assert not [p for p in (tmp_path / "backups").iterdir() if "-md-" in p.name]  # MD mode none
