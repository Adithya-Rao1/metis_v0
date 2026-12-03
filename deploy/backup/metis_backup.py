#!/usr/bin/env python3
# ruff: noqa: E501
"""Metis backups: encrypted pg_dump + MD jobs archive, restore-verified, rotated. Exit code 0 only if every step passed.

    metis_backup.py backup             dump -> verify by restoring into a scratch database -> encrypt -> MD archive -> rotate
    metis_backup.py prune              apply the retention policy only
    metis_backup.py restore --file F   decrypt F (needs the PRIVATE key, supplied at run time, never on the server) and restore it

What "verified" means here (and what it does not):
  * The dump is taken inside a REPEATABLE READ snapshot that stays open; per-table row counts and an md5 over every row's text
    are computed in that same snapshot, so they are exact for the dump (no race with live writes).
  * The dump is restored into a throwaway database (created and dropped by the backup role) and the same counts/checksums
    plus catalog counts (policies, functions, indexes, constraints, triggers) are compared. Any difference fails the run.
  * Only then is the dump encrypted with a PUBLIC key (age recipient, or gpg public key) and the plaintext deleted.
  * The encrypted file itself is checked for size and header only: the server cannot decrypt it (no private key), so the
    decrypt-and-restore of the final artifact is the operator's restore drill (docs/runbooks/DEPLOY.md), not this script.

Configuration is by environment (names only here, values in deploy/.env):
  METIS_BACKUP_DATABASE_URL    libpq URI or key=value string for the metis_backup role (sslmode=verify-full recommended)
  METIS_BACKUP_AGE_RECIPIENT   age public key (age1...) or path to a recipients file, OR
  METIS_BACKUP_GPG_RECIPIENT / METIS_BACKUP_GPG_PUBKEY_FILE   gpg key id and/or an exported PUBLIC key file
  METIS_BACKUP_DIR (/backups)  METIS_MD_ROOT (/var/lib/metis/md)  METIS_BACKUP_TMP (<dir>/.tmp)
  METIS_BACKUP_KEEP_DAILY (7)  METIS_BACKUP_KEEP_WEEKLY (4)  METIS_BACKUP_MD_MODE (none|meta|full, default meta)
  METIS_BACKUP_MD_META_MAX_BYTES (5242880)  METIS_BACKUP_ALLOW_LONG_RETENTION (0)
  PG_DUMP, PG_RESTORE, AGE, GPG   override the tool paths
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess  # noqa: S404 - fixed argv lists only, no shell
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

NAME_RE = re.compile(r"^metis-(?P<kind>db|md)-(?P<ts>\d{8}T\d{6}Z)\.(?:dump|tar\.gz)\.(?:age|gpg)$")
AGE_HEADER = b"age-encryption.org/v1"
DELETION_PROMISE_DAYS = (
    30  # docs/OPERATIONS.md section 6: backups containing deleted users' data expire within 30 days
)
_PG_ENV = {
    "host": "PGHOST",
    "hostaddr": "PGHOSTADDR",
    "port": "PGPORT",
    "user": "PGUSER",
    "password": "PGPASSWORD",
    "dbname": "PGDATABASE",
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
    "connect_timeout": "PGCONNECT_TIMEOUT",
}


class BackupError(RuntimeError):
    """A step failed; the message never contains credentials."""


class ConfigError(BackupError):
    pass


def log(msg: str) -> None:
    print(
        f"{dt.datetime.now(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')} backup: {msg}", file=sys.stderr, flush=True
    )


# ------------------------------------------------------------------------------------------------------- configuration
@dataclasses.dataclass
class Config:
    database_url: str
    backup_dir: Path
    tmp_dir: Path
    md_root: Path
    keep_daily: int = 7
    keep_weekly: int = 4
    md_mode: str = "meta"
    md_meta_max_bytes: int = 5 * 1024 * 1024
    age_recipient: str = ""
    gpg_recipient: str = ""
    gpg_pubkey_file: str = ""
    pg_dump: str = "pg_dump"
    pg_restore: str = "pg_restore"
    age: str = "age"
    gpg: str = "gpg"

    @property
    def method(self) -> str:
        return "age" if self.age_recipient else "gpg"

    @property
    def max_age_days(self) -> int:
        return max(self.keep_daily, 7 * self.keep_weekly)


def _int(env: dict[str, str], name: str, default: int, lo: int = 0) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
    if v < lo:
        raise ConfigError(f"{name} must be at least {lo}")
    return v


def manifest_name(name: str) -> str:
    m = NAME_RE.match(name)
    if not m:
        raise BackupError(f"not a backup file name: {name}")
    return f"metis-{m['kind']}-{m['ts']}.json"


def load_config(
    env: dict[str, str] | None = None, need_database: bool = True, need_key: bool = True
) -> Config:
    env = dict(os.environ if env is None else env)
    url = env.get("METIS_BACKUP_DATABASE_URL", "").strip()
    if need_database and not url:
        raise ConfigError("METIS_BACKUP_DATABASE_URL is not set")
    bdir = Path(env.get("METIS_BACKUP_DIR") or "/backups")
    cfg = Config(
        database_url=url,
        backup_dir=bdir,
        tmp_dir=Path(env.get("METIS_BACKUP_TMP") or bdir / ".tmp"),
        md_root=Path(env.get("METIS_MD_ROOT") or "/var/lib/metis/md"),
        keep_daily=_int(env, "METIS_BACKUP_KEEP_DAILY", 7, 1),
        keep_weekly=_int(env, "METIS_BACKUP_KEEP_WEEKLY", 4, 0),
        md_mode=(env.get("METIS_BACKUP_MD_MODE") or "meta").strip().lower(),
        md_meta_max_bytes=_int(env, "METIS_BACKUP_MD_META_MAX_BYTES", 5 * 1024 * 1024, 1),
        age_recipient=env.get("METIS_BACKUP_AGE_RECIPIENT", "").strip(),
        gpg_recipient=env.get("METIS_BACKUP_GPG_RECIPIENT", "").strip(),
        gpg_pubkey_file=env.get("METIS_BACKUP_GPG_PUBKEY_FILE", "").strip(),
        pg_dump=env.get("PG_DUMP") or "pg_dump",
        pg_restore=env.get("PG_RESTORE") or "pg_restore",
        age=env.get("AGE") or "age",
        gpg=env.get("GPG") or "gpg",
    )
    if cfg.md_mode not in ("none", "meta", "full"):
        raise ConfigError("METIS_BACKUP_MD_MODE must be none, meta or full")
    if cfg.age_recipient and (cfg.gpg_recipient or cfg.gpg_pubkey_file):
        raise ConfigError("configure either an age recipient or a gpg key, not both")
    if need_key and not (cfg.age_recipient or cfg.gpg_recipient or cfg.gpg_pubkey_file):
        raise ConfigError(
            "no encryption key: set METIS_BACKUP_AGE_RECIPIENT (public key) or METIS_BACKUP_GPG_*; backups are never written in clear"
        )
    if cfg.age_recipient and not (
        re.fullmatch(r"age1[0-9a-z]{50,}", cfg.age_recipient) or Path(cfg.age_recipient).is_file()
    ):
        raise ConfigError(
            "METIS_BACKUP_AGE_RECIPIENT is neither an age1... public key nor a readable recipients file"
        )
    if cfg.max_age_days > DELETION_PROMISE_DAYS and env.get("METIS_BACKUP_ALLOW_LONG_RETENTION") != "1":
        raise ConfigError(
            f"retention would keep backups up to {cfg.max_age_days} days, longer than the {DELETION_PROMISE_DAYS}-day "
            "deletion promise (docs/OPERATIONS.md section 6); lower KEEP_DAILY/KEEP_WEEKLY or set "
            "METIS_BACKUP_ALLOW_LONG_RETENTION=1 and purge deleted users' data from backups by hand"
        )
    return cfg


# ---------------------------------------------------------------------------------------------------------- subprocess
def pg_env(dsn: str, dbname: str | None = None) -> dict[str, str]:
    """Environment for libpq tools built from a connection string, so no password ever appears in an argv."""
    parts = conninfo_to_dict(dsn)
    if dbname is not None:
        parts["dbname"] = dbname
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    for key, var in _PG_ENV.items():
        if parts.get(key) not in (None, ""):
            env[var] = str(parts[key])
    return env


def run(argv: list[str], env: dict[str, str] | None = None, what: str = "") -> subprocess.CompletedProcess:
    try:
        r = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)  # noqa: S603
    except FileNotFoundError:
        raise BackupError(f"{what or argv[0]}: program not found: {argv[0]}") from None
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-5:]
        raise BackupError(f"{what or argv[0]} failed (exit {r.returncode}): " + " | ".join(tail))
    return r


# ------------------------------------------------------------------------------------------------------- stats / verify
def collect_stats(conn: psycopg.Connection) -> dict[str, Any]:
    """Per-table row count + md5 over the md5 of every row's text, plus catalog counts. Deterministic for equal data."""
    tables = conn.execute(
        "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
        "AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%' ORDER BY 1, 2"
    ).fetchall()
    out: dict[str, Any] = {"tables": {}}
    for schema, rel in tables:
        q = sql.SQL(
            "SELECT count(*), md5(coalesce(string_agg(md5(t::text), '' ORDER BY md5(t::text)), '')) FROM {}.{} AS t"
        ).format(sql.Identifier(schema), sql.Identifier(rel))
        count, digest = conn.execute(q).fetchone()
        out["tables"][f"{schema}.{rel}"] = {"rows": int(count), "md5": digest}
    cat = conn.execute(
        "SELECT "
        "(SELECT count(*) FROM pg_policies WHERE schemaname NOT IN ('pg_catalog','information_schema')), "
        "(SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema')), "
        "(SELECT count(*) FROM pg_indexes WHERE schemaname NOT IN ('pg_catalog','information_schema')), "
        "(SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema')), "
        "(SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        " WHERE NOT t.tgisinternal AND n.nspname NOT IN ('pg_catalog','information_schema'))"
    ).fetchone()
    out["catalog"] = dict(
        zip(("policies", "functions", "indexes", "constraints", "triggers"), map(int, cat), strict=True)
    )
    return out


def diff_stats(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for name in sorted(set(expected["tables"]) | set(actual["tables"])):
        a, b = expected["tables"].get(name), actual["tables"].get(name)
        if a is None or b is None:
            problems.append(f"table {name}: {'missing after restore' if b is None else 'not in the source'}")
        elif a != b:
            problems.append(
                f"table {name}: rows {a['rows']} vs {b['rows']}, checksum {'differs' if a['md5'] != b['md5'] else 'equal'}"
            )
    for k in sorted(set(expected["catalog"]) | set(actual["catalog"])):
        if expected["catalog"].get(k) != actual["catalog"].get(k):
            problems.append(f"catalog {k}: {expected['catalog'].get(k)} vs {actual['catalog'].get(k)}")
    return problems


def _utc(conn: psycopg.Connection) -> None:
    conn.execute("SET TIME ZONE 'UTC'")
    conn.execute("SET extra_float_digits = 3")


# ------------------------------------------------------------------------------------------------------------ encrypt
def new_gnupg_home(fallback: Path) -> Path:
    """A private GNUPGHOME with a SHORT path (gpg-agent sockets live inside it and unix socket paths are limited to ~100 bytes)."""
    base = Path("/tmp") if os.access("/tmp", os.W_OK) else fallback  # noqa: S108 - a 0700 mkdtemp directory inside it
    home = Path(tempfile.mkdtemp(prefix="mg", dir=str(base)))
    os.chmod(home, 0o700)
    return home


def drop_gnupg_home(env: dict[str, str]) -> None:
    with contextlib.suppress(Exception):
        subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=env, capture_output=True, check=False)  # noqa: S603, S607
    shutil.rmtree(env["GNUPGHOME"], ignore_errors=True)


def _gpg_home(cfg: Config, tmp: Path) -> tuple[dict[str, str], str]:
    home = new_gnupg_home(tmp)
    env = {**os.environ, "GNUPGHOME": str(home)}
    recipient = cfg.gpg_recipient
    if cfg.gpg_pubkey_file:
        run(
            [cfg.gpg, "--batch", "--quiet", "--import", cfg.gpg_pubkey_file],
            env,
            "gpg import of the public key",
        )
        if not recipient:
            r = run([cfg.gpg, "--batch", "--with-colons", "--list-keys"], env, "gpg list-keys")
            fprs = [ln.split(":")[9] for ln in r.stdout.splitlines() if ln.startswith("fpr:")]
            if not fprs:
                raise BackupError("the gpg public key file contains no key")
            recipient = fprs[0]
    if not recipient:
        raise ConfigError("METIS_BACKUP_GPG_RECIPIENT or METIS_BACKUP_GPG_PUBKEY_FILE is required for gpg")
    return env, recipient


def encrypt_file(cfg: Config, src: Path, dest: Path) -> None:
    """Encrypt src to dest with the PUBLIC key only; writes dest atomically and checks its header."""
    part = dest.with_name(dest.name + ".partial")
    with contextlib.suppress(FileNotFoundError):
        part.unlink()
    try:
        if cfg.method == "age":
            flag = "-r" if re.fullmatch(r"age1[0-9a-z]+", cfg.age_recipient) else "-R"
            run([cfg.age, flag, cfg.age_recipient, "-o", str(part), str(src)], None, "age encryption")
        else:
            env, recipient = _gpg_home(cfg, src.parent)
            try:
                run(
                    [
                        cfg.gpg,
                        "--batch",
                        "--yes",
                        "--quiet",
                        "--trust-model",
                        "always",
                        "--no-armor",
                        "--compress-algo",
                        "none",
                        "-r",
                        recipient,
                        "-o",
                        str(part),
                        "--encrypt",
                        str(src),
                    ],
                    env,
                    "gpg encryption",
                )
            finally:
                drop_gnupg_home(env)
        check_encrypted(cfg, part)
        os.chmod(part, 0o600)
        os.replace(part, dest)
    finally:
        with contextlib.suppress(FileNotFoundError):
            part.unlink()


def check_encrypted(cfg: Config, path: Path) -> None:
    """The server cannot decrypt (no private key): confirm the artifact is non-empty and really an encrypted container."""
    if not path.is_file() or path.stat().st_size < 64:
        raise BackupError("encrypted artifact is missing or implausibly small")
    if cfg.method == "age":
        with path.open("rb") as fh:
            if not fh.read(len(AGE_HEADER)) == AGE_HEADER:
                raise BackupError("encrypted artifact does not carry an age header")
    else:
        home = new_gnupg_home(path.parent)
        try:
            # --list-packets also tries to decrypt, which must fail here (no secret key): only the packet listing matters.
            r = subprocess.run(  # noqa: S603
                [cfg.gpg, "--homedir", str(home), "--batch", "--list-packets", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            raise BackupError("gpg: program not found") from None
        finally:
            shutil.rmtree(home, ignore_errors=True)
        out = r.stdout + r.stderr
        if "pubkey enc packet" not in out and "encrypted with" not in out:
            raise BackupError("encrypted artifact has no public-key encrypted session packet")


def suffix(cfg: Config) -> str:
    return "age" if cfg.method == "age" else "gpg"


# ---------------------------------------------------------------------------------------------------------------- backup
def stamp(now: dt.datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%SZ")


def backup_database(cfg: Config, tmp: Path, ts: str) -> dict[str, Any]:
    """Dump in an exported snapshot, restore into a scratch database, compare, encrypt. Returns the manifest."""
    src = psycopg.connect(cfg.database_url, autocommit=True)
    scratch_name = f"metis_verify_{uuid.uuid4().hex[:12]}"
    admin = None
    try:
        _utc(src)
        src.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = src.execute("SELECT pg_export_snapshot()").fetchone()[0]
        expected = collect_stats(src)
        dump = tmp / f"metis-db-{ts}.dump"
        run(
            [cfg.pg_dump, "--format=custom", "--no-sync", f"--snapshot={snapshot}", "--file", str(dump)],
            pg_env(cfg.database_url),
            "pg_dump",
        )
        src.execute("COMMIT")
        if dump.stat().st_size == 0:
            raise BackupError("pg_dump produced an empty file")
        log(
            f"dump taken: {len(expected['tables'])} tables, {sum(t['rows'] for t in expected['tables'].values())} rows"
        )

        admin = psycopg.connect(cfg.database_url, autocommit=True)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(scratch_name)))
        run(
            [
                cfg.pg_restore,
                "--no-owner",
                "--no-privileges",
                "--exit-on-error",
                "--dbname",
                scratch_name,
                str(dump),
            ],
            pg_env(cfg.database_url),
            "pg_restore into the scratch database",
        )
        with psycopg.connect(make_conninfo(cfg.database_url, dbname=scratch_name), autocommit=True) as chk:
            _utc(chk)
            actual = collect_stats(chk)
        problems = diff_stats(expected, actual)
        if problems:
            raise BackupError("restore verification FAILED: " + "; ".join(problems[:8]))
        log("restore verification passed (row counts, row checksums and catalog counts match)")

        dest = cfg.backup_dir / f"metis-db-{ts}.dump.{suffix(cfg)}"
        encrypt_file(cfg, dump, dest)
        return {
            "kind": "db",
            "file": dest.name,
            "sha256": sha256_of(dest),
            "bytes": dest.stat().st_size,
            "created": ts,
            "verified_restore": True,
            "stats": expected,
        }
    finally:
        with contextlib.suppress(Exception):
            src.close()
        if admin is not None:
            with contextlib.suppress(Exception):
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(scratch_name))
                )
            with contextlib.suppress(Exception):
                admin.close()


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_md(cfg: Config, tmp: Path, ts: str) -> dict[str, Any] | None:
    """tar.gz of the MD job folders (symlinks never followed). 'meta' keeps files up to md_meta_max_bytes, 'full' everything."""
    if cfg.md_mode == "none":
        return None
    root = cfg.md_root
    if not root.is_dir():
        log(f"MD root {root} does not exist: nothing to archive")
        return None
    archive = tmp / f"metis-md-{ts}.tar.gz"
    added = skipped_big = vanished = 0
    with tarfile.open(archive, "w:gz") as tar:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if not (Path(dirpath) / d).is_symlink()]
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                try:
                    st = p.lstat()
                    if not p.is_file() or p.is_symlink():
                        continue
                    if cfg.md_mode == "meta" and st.st_size > cfg.md_meta_max_bytes:
                        skipped_big += 1
                        continue
                    tar.add(p, arcname=str(p.relative_to(root)), recursive=False)
                    added += 1
                except FileNotFoundError:  # a running job removed/renamed a temp file
                    vanished += 1
    with tarfile.open(archive, "r:gz") as tar:  # re-read the whole stream: a truncated archive fails here
        members = sum(1 for _ in tar)
    if members != added:
        raise BackupError(f"MD archive check failed: wrote {added} files, reads back {members}")
    dest = cfg.backup_dir / f"metis-md-{ts}.tar.gz.{suffix(cfg)}"
    encrypt_file(cfg, archive, dest)
    log(
        f"MD archive ({cfg.md_mode}): {added} files, {skipped_big} larger files left out, {vanished} vanished"
    )
    return {
        "kind": "md",
        "file": dest.name,
        "sha256": sha256_of(dest),
        "bytes": dest.stat().st_size,
        "created": ts,
        "mode": cfg.md_mode,
        "files": added,
        "left_out_large": skipped_big,
    }


# ---------------------------------------------------------------------------------------------------------------- prune
def parse_ts(name: str) -> tuple[str, dt.datetime] | None:
    m = NAME_RE.match(name)
    if not m:
        return None
    return m["kind"], dt.datetime.strptime(m["ts"], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)


def select_keep(stamps: list[dt.datetime], now: dt.datetime, daily: int, weekly: int) -> set[dt.datetime]:
    """Newest backup per calendar day for the last `daily` days (today included) and newest per ISO week for the last
    `weekly` weeks (this week included). The newest backup is always kept. Calendar windows, not 'the last N that exist',
    so a gap in backups never stretches retention past max(daily, 7*weekly) days."""
    keep: set[dt.datetime] = set()
    today = now.date()
    first_day = today - dt.timedelta(days=daily - 1)
    this_monday = today - dt.timedelta(days=today.weekday())
    first_week = this_monday - dt.timedelta(weeks=max(weekly, 1) - 1)
    best_day: dict[dt.date, dt.datetime] = {}
    best_week: dict[dt.date, dt.datetime] = {}
    for s in stamps:
        d = s.date()
        if first_day <= d <= today and (d not in best_day or s > best_day[d]):
            best_day[d] = s
        monday = d - dt.timedelta(days=d.weekday())
        if (
            weekly > 0
            and first_week <= monday <= this_monday
            and (monday not in best_week or s > best_week[monday])
        ):
            best_week[monday] = s
    keep.update(best_day.values())
    keep.update(best_week.values())
    if stamps:
        keep.add(max(stamps))
    return keep


def prune(cfg: Config, now: dt.datetime | None = None) -> list[str]:
    now = now or dt.datetime.now(dt.UTC)
    removed: list[str] = []
    files: dict[str, list[tuple[dt.datetime, Path]]] = {"db": [], "md": []}
    for p in cfg.backup_dir.iterdir():
        parsed = parse_ts(p.name)
        if parsed:
            files[parsed[0]].append((parsed[1], p))
    for kind, items in files.items():
        keep = select_keep([t for t, _ in items], now, cfg.keep_daily, cfg.keep_weekly)
        for t, p in items:
            if t in keep:
                continue
            p.unlink()
            with contextlib.suppress(FileNotFoundError):
                (cfg.backup_dir / manifest_name(p.name)).unlink()
            removed.append(p.name)
            log(f"pruned {kind} backup {p.name}")
    return removed


# ------------------------------------------------------------------------------------------------------------ status
def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_status(cfg: Config, ok: bool, **extra: Any) -> None:
    with contextlib.suppress(OSError):
        write_json_atomic(
            cfg.backup_dir / "last_backup.json",
            {"ok": ok, "finished_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), **extra},
        )


def cmd_backup(cfg: Config) -> int:
    cfg.backup_dir.mkdir(parents=True, exist_ok=True)
    os.makedirs(cfg.tmp_dir, mode=0o700, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="run-", dir=str(cfg.tmp_dir)))
    os.chmod(tmp, 0o700)
    ts = stamp(dt.datetime.now(dt.UTC))
    try:
        manifests = []
        db = backup_database(cfg, tmp, ts)
        write_json_atomic(cfg.backup_dir / f"metis-db-{ts}.json", db)
        manifests.append(db)
        md = backup_md(cfg, tmp, ts)
        if md:
            write_json_atomic(cfg.backup_dir / f"metis-md-{ts}.json", md)
            manifests.append(md)
        removed = prune(cfg)
        write_status(cfg, True, files=[m["file"] for m in manifests], pruned=len(removed))
        log("backup finished OK: " + ", ".join(m["file"] for m in manifests))
        return 0
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        log(f"backup FAILED: {msg}")
        write_status(cfg, False, error=msg[:500])
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # removes the plaintext dump and archive


# --------------------------------------------------------------------------------------------------------------- restore
def decrypt_file(cfg: Config, src: Path, dest: Path, identity: str | None) -> None:
    if src.name.endswith(".age"):
        if not identity:
            raise ConfigError("--identity (the age private key file) is required for an .age backup")
        run([cfg.age, "--decrypt", "-i", identity, "-o", str(dest), str(src)], None, "age decryption")
    elif src.name.endswith(".gpg"):
        env = dict(os.environ)
        home = None
        if identity:
            home = new_gnupg_home(dest.parent)
            env["GNUPGHOME"] = str(home)
            run([cfg.gpg, "--batch", "--quiet", "--import", identity], env, "gpg import of the secret key")
        try:
            run(
                [cfg.gpg, "--batch", "--yes", "--quiet", "-o", str(dest), "--decrypt", str(src)],
                env,
                "gpg decryption",
            )
        finally:
            if home:
                drop_gnupg_home(env)
    else:
        raise ConfigError("backup file must end in .age or .gpg")


def cmd_restore(cfg: Config, args: argparse.Namespace) -> int:
    target = args.target_url or os.environ.get("METIS_RESTORE_DATABASE_URL", "")
    if not target:
        raise ConfigError(
            "--target-url or METIS_RESTORE_DATABASE_URL is required (a superuser/owner URL of the TARGET database)"
        )
    src = Path(args.file)
    manifest_path = src.with_name(manifest_name(src.name))
    tmp = Path(tempfile.mkdtemp(prefix="restore-", dir=args.workdir or None))
    os.chmod(tmp, 0o700)
    try:
        plain = tmp / "restore.dump"
        decrypt_file(cfg, src, plain, args.identity)
        argv = [cfg.pg_restore, "--exit-on-error"]
        if args.clean:
            argv += ["--clean", "--if-exists"]
        if args.no_owner:
            argv.append("--no-owner")
        argv += ["--dbname", conninfo_to_dict(target).get("dbname") or "metis", str(plain)]
        run(argv, pg_env(target), "pg_restore")
        log("restore finished; comparing with the manifest")
        if manifest_path.is_file():
            expected = json.loads(manifest_path.read_text())["stats"]
            with psycopg.connect(target, autocommit=True) as c:
                _utc(c)
                problems = diff_stats(expected, collect_stats(c))
            if problems:
                raise BackupError("restored data does not match the manifest: " + "; ".join(problems[:8]))
            log("restored data matches the manifest (row counts and checksums)")
        else:
            log("no manifest next to the file: skipped the comparison")
        return 0
    except Exception as exc:
        log(f"restore FAILED: {type(exc).__name__}: {exc}")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("backup")
    sub.add_parser("prune")
    rp = sub.add_parser("restore")
    rp.add_argument("--file", required=True, help="an encrypted metis-db-*.dump.age|gpg file")
    rp.add_argument(
        "--identity",
        help="private key file (age identity, or a gpg secret key to import); supplied at run time",
    )
    rp.add_argument(
        "--target-url", help="libpq URL of the target database (default: METIS_RESTORE_DATABASE_URL)"
    )
    rp.add_argument(
        "--clean", action="store_true", help="drop existing objects first (pg_restore --clean --if-exists)"
    )
    rp.add_argument(
        "--no-owner",
        action="store_true",
        help="do not restore ownership (NOT for the production schema: see the runbook)",
    )
    rp.add_argument("--workdir", help="directory for the temporary decrypted dump (default: system temp)")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "restore":
            cfg = Config(
                database_url="",
                backup_dir=Path("."),
                tmp_dir=Path("."),
                md_root=Path("."),
                pg_restore=os.environ.get("PG_RESTORE") or "pg_restore",
                age=os.environ.get("AGE") or "age",
                gpg=os.environ.get("GPG") or "gpg",
            )
            return cmd_restore(cfg, args)
        cfg = load_config(need_database=args.cmd == "backup", need_key=args.cmd == "backup")
        if args.cmd == "prune":
            prune(cfg)
            return 0
        return cmd_backup(cfg)
    except ConfigError as exc:
        log(f"configuration error: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
