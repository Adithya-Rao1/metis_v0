#!/usr/bin/env python3
# ruff: noqa: E501
"""Account-deletion drill: prove that `DELETE /account/data` really removes a user's data. Exit 0 only if every check passes.

    deletion_drill.py --base-url https://HOST/api --admin-db-url postgresql://... [--md-root DIR] [--backup-dir DIR]

What it does (all against a THROWAWAY account whose address ends in @metis-drill.invalid, never a real user):
  1. creates the account directly in the database (verified, current terms accepted): the preview has no mail delivery for
     the drill to read a verification link from, and registering through the API would need one;
  2. signs in through the public API, creates a project, grants a consent, logs out and in again (a session revocation row),
     and adds a compound, a note and a measurement (database), an MD job folder (volume) and a Lead Studio adapter file
     (optional --lead-adapters-dir);
  3. calls DELETE /account/data with the password, exactly like the web page does;
  4. checks that nothing is left: the account row, EVERY table that has an owner_id column (found from the catalog, so a
     table added later is covered), the old session cookie no longer works, a new login fails, the MD job folders and the
     adapter folder are gone, deletion_request holds one 'account' row due for backup purge in about 30 days, and the
     audit log keeps the user id but never the email;
  5. with --backup-dir: reports every backup older than the 30-day promise (they may still hold the deleted data).
Whatever happens, leftovers of the throwaway account are removed at the end (and reported).

backend/mdprep registers an account-deletion hook that stops the user's simulations and removes their MD job folders, so the
drill expects them gone. If a deployment keeps them until the retention purge (14 days) instead, --md-retention-ok
downgrades that single check to a warning (use it only once the owner accepts that).

Needs: python3, psycopg, bcrypt (all in the deploy/backup image). Only the standard library is used for HTTP.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import bcrypt
import psycopg
from psycopg import sql

PASSWORD = "Drill-" + uuid.uuid4().hex  # random per run; never logged
COOKIE_SESSION = "metis_session"
COOKIE_CSRF = "metis_csrf"
CSRF_HEADER = "X-CSRF-Token"


class Check:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, level: str, name: str, detail: str = "") -> None:
        self.rows.append((level, name, detail))
        print(f"{level:4}  {name}" + (f": {detail}" if detail else ""), flush=True)

    def ok(self, cond: bool, name: str, detail: str = "", level_if_false: str = "FAIL") -> bool:
        self.add("PASS" if cond else level_if_false, name, "" if cond else detail)
        return cond

    @property
    def failed(self) -> bool:
        return any(r[0] == "FAIL" for r in self.rows)


class Http:
    """Tiny client with a manual cookie jar: a Secure cookie must still be sent when the drill talks plain HTTP to the app."""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | None]:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": "metis-deletion-drill"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if method not in ("GET", "HEAD", "OPTIONS") and COOKIE_CSRF in self.cookies:
            headers[CSRF_HEADER] = self.cookies[COOKIE_CSRF]
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)  # noqa: S310 - operator-supplied URL
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
                status, raw, set_cookies = resp.status, resp.read(), resp.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as e:
            status, raw, set_cookies = e.code, e.read(), e.headers.get_all("Set-Cookie") or []
        for sc in set_cookies:
            name, _, rest = sc.partition("=")
            value = rest.split(";", 1)[0]
            if "max-age=0" in sc.lower() or value == "" or "expires=thu, 01 jan 1970" in sc.lower():
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None


def prehash(pw: str) -> bytes:
    """Same pre-hash as backend/accounts/security.py (SHA-256 then base64 before bcrypt, so every character counts)."""
    return base64.b64encode(hashlib.sha256(pw.encode("utf-8")).digest())


def owner_tables(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'owner_id' AND NOT a.attisdropped "
        "WHERE c.relkind IN ('r','p') AND c.relnamespace = 'public'::regnamespace ORDER BY 1"
    ).fetchall()
    return [r[0] for r in rows]


def count_owned(conn: psycopg.Connection, uid: uuid.UUID) -> dict[str, int]:
    out: dict[str, int] = {}
    for t in owner_tables(conn):
        n = conn.execute(
            sql.SQL("SELECT count(*) FROM {} WHERE owner_id = %s").format(sql.Identifier(t)), (uid,)
        ).fetchone()[0]
        out[t] = int(n)
    out["app_user"] = int(conn.execute("SELECT count(*) FROM app_user WHERE id = %s", (uid,)).fetchone()[0])
    return out


def seed(conn: psycopg.Connection, http: Http, email: str, terms_version: str) -> uuid.UUID:
    uid = conn.execute(
        "INSERT INTO app_user (email_lower, password_hash, email_verified_at) VALUES (%s, %s, now()) RETURNING id",
        (email, bcrypt.hashpw(prehash(PASSWORD), bcrypt.gensalt(rounds=10)).decode("ascii")),
    ).fetchone()[0]
    for doc in ("terms", "privacy", "disclaimer"):
        conn.execute(
            "INSERT INTO terms_acceptance (owner_id, document, version) VALUES (%s, %s, %s)",
            (uid, doc, terms_version),
        )
    return uid


def login(http: Http, email: str) -> tuple[int, dict | None]:
    http.cookies.pop(COOKIE_SESSION, None)
    http.request("GET", "/auth/csrf")
    return http.request("POST", "/auth/login", {"email": email, "password": PASSWORD})


def run(args: argparse.Namespace, chk: Check) -> None:
    http = Http(args.base_url)
    email = f"drill-{uuid.uuid4().hex[:12]}@metis-drill.invalid"
    md_root = Path(args.md_root) if args.md_root else None
    adapters = Path(args.lead_adapters_dir) if args.lead_adapters_dir else None
    uid: uuid.UUID | None = None
    with psycopg.connect(args.admin_db_url, autocommit=True) as conn:
        try:
            status, terms = http.request("GET", "/auth/terms")
            if status != 200 or not terms:
                chk.add("FAIL", "API reachable", f"GET /auth/terms answered {status}")
                return
            uid = seed(conn, http, email, terms["version"])
            status, body = login(http, email)
            if not chk.ok(status == 200, "throwaway account can sign in", f"login answered {status}"):
                return
            status, proj = http.request("POST", "/projects", {"name": "deletion drill"})
            chk.ok(status == 201, "project created through the API", f"answered {status}")
            status, _ = http.request("POST", "/consents", {"scope": "analytics", "granted": True})
            chk.ok(status == 200, "consent granted through the API", f"answered {status}")
            http.request("POST", "/auth/logout")  # writes a session_revocation row
            status, _ = login(http, email)
            if not chk.ok(status == 200, "signed in again after logout", f"login answered {status}"):
                return
            pid = (
                proj["id"]
                if proj and "id" in proj
                else conn.execute("SELECT id FROM project WHERE owner_id = %s", (uid,)).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO compound (owner_id, project_id, smiles, canonical_smiles) VALUES (%s, %s, 'CCO', 'CCO')",
                (uid, pid),
            )
            conn.execute(
                "INSERT INTO note (owner_id, project_id, body) VALUES (%s, %s, 'drill note')", (uid, pid)
            )
            md_dirs: list[Path] = []
            if md_root is not None:
                job = md_root / uid.hex / uuid.uuid4().hex
                job.mkdir(parents=True)
                (job / "meta.json").write_text(
                    json.dumps(
                        {
                            "id": job.name,
                            "kind": "drill",
                            "state": "done",
                            "created": dt.datetime.now(dt.UTC).timestamp(),
                            "params": {},
                        }
                    )
                )
                (job / "prod.xtc").write_bytes(b"drill")
                md_dirs.append(md_root / uid.hex)
            adapter_dir = None
            if adapters is not None:
                adapter_dir = adapters / str(uid)
                adapter_dir.mkdir(parents=True, exist_ok=True)
                (adapter_dir / "drill.pt").write_bytes(b"drill")

            before = count_owned(conn, uid)
            revocations = conn.execute(
                "SELECT count(*) FROM session_revocation WHERE owner_id = %s", (uid,)
            ).fetchone()[0]
            chk.ok(
                before["app_user"] == 1
                and before.get("project", 0) >= 1
                and before.get("compound", 0) >= 1
                and before.get("consent", 0) >= 1,
                "account holds data before deletion",
                str({k: v for k, v in before.items() if v}),
            )
            chk.ok(revocations >= 1, "a session revocation row exists before deletion", "logout wrote none")
            old_session = http.cookies.get(COOKIE_SESSION, "")

            status, body = http.request("DELETE", "/account/data", {"password": PASSWORD})
            if not chk.ok(
                status == 200 and body and body.get("status") == "deleted",
                "DELETE /account/data answers 'deleted'",
                f"answered {status}",
            ):
                return
            chk.ok(
                body.get("backups_purge_within_days") == 30,
                "the response states the 30-day backup purge window",
                f"got {body.get('backups_purge_within_days')}",
            )
            chk.ok(
                COOKIE_SESSION not in http.cookies,
                "the response clears the session cookie",
                "cookie still set",
            )

            after = count_owned(conn, uid)
            left = {k: v for k, v in after.items() if v and k != "deletion_request"}
            chk.ok(
                not left,
                "no row is left in the account table or any table with an owner_id column",
                f"left: {left}",
            )
            chk.add(
                "INFO",
                f"checked {len(after) - 1} owner tables: "
                + ", ".join(sorted(t for t in after if t != "app_user")),
            )
            rev = conn.execute(
                "SELECT count(*) FROM session_revocation WHERE owner_id = %s", (uid,)
            ).fetchone()[0]
            chk.ok(rev == 0, "session revocation rows are gone", f"{rev} left")
            tok = conn.execute("SELECT count(*) FROM auth_token WHERE owner_id = %s", (uid,)).fetchone()[0]
            chk.ok(tok == 0, "auth tokens are gone", f"{tok} left")

            dr = conn.execute(
                "SELECT scope, backups_purge_due, backups_purged_at FROM deletion_request WHERE owner_id = %s",
                (uid,),
            ).fetchall()
            ok_dr = len(dr) == 1 and dr[0][0] == "account"
            chk.ok(ok_dr, "exactly one deletion_request row (scope account) was recorded", f"found {dr}")
            if ok_dr:
                days = (dr[0][1] - dt.datetime.now(dt.UTC)).total_seconds() / 86400
                chk.ok(28 <= days <= 30.5, "backups_purge_due is about 30 days away", f"{days:.1f} days")
            audit = conn.execute(
                "SELECT action, resource, detail::text FROM audit_log WHERE actor_id = %s", (uid,)
            ).fetchall()
            chk.ok(
                any(a[0] == "account_delete" for a in audit),
                "an account_delete audit row exists (user id only)",
                f"audit rows: {[a[0] for a in audit]}",
            )
            chk.ok(
                not any(email in " ".join(str(x) for x in a) for a in audit),
                "the audit log never holds the email address",
                "email found in audit_log",
            )

            probe = Http(args.base_url)
            probe.cookies[COOKIE_SESSION] = old_session
            status, _ = probe.request("GET", "/auth/me")
            chk.ok(status == 401, "the old session cookie is rejected", f"GET /auth/me answered {status}")
            status, _ = login(Http(args.base_url), email)
            chk.ok(status in (401, 403), "signing in again fails", f"login answered {status}")

            if md_root is not None:
                gone = not any(d.exists() and any(d.iterdir()) for d in md_dirs)
                level = "WARN" if args.md_retention_ok else "FAIL"
                chk.ok(
                    gone,
                    "MD prep job folders of the user are removed",
                    "folders still on the volume after DELETE /account/data: the mdprep deletion hook did not remove them (they would live until the retention purge, 14 days)",
                    level_if_false=level,
                )
            if adapter_dir is not None:
                chk.ok(
                    not adapter_dir.exists(),
                    "Lead Studio adapter folder is removed",
                    f"{adapter_dir} still exists",
                )
            if args.backup_dir:
                check_backups(chk, Path(args.backup_dir))
        finally:
            leftovers = cleanup(conn, uid, email, md_root, adapters)
            if leftovers:
                chk.add("INFO", "cleanup removed leftovers of the throwaway account", ", ".join(leftovers))


def check_backups(chk: Check, directory: Path) -> None:
    now = dt.datetime.now(dt.UTC)
    old = []
    for p in directory.glob("metis-*.*"):
        m = re.match(r"^metis-(?:db|md)-(\d{8}T\d{6}Z)\.", p.name)
        if m and not p.name.endswith(".json"):
            ts = dt.datetime.strptime(m[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)
            if (now - ts).days > 30:
                old.append(p.name)
    chk.ok(
        not old,
        "no backup is older than the 30-day purge window",
        f"{len(old)} older backups may still hold deleted data: {sorted(old)[:5]}",
    )
    chk.add(
        "INFO",
        "backups newer than 30 days DO still contain the throwaway account until they rotate out (documented retention)",
    )


def cleanup(
    conn: psycopg.Connection, uid: uuid.UUID | None, email: str, md_root: Path | None, adapters: Path | None
) -> list[str]:
    """Remove whatever the throwaway account left behind (files first, then rows). The audit_log is append-only by design
    and keeps the user id after deletion (docs/OPERATIONS.md section 6); the drill leaves those rows in place."""
    left: list[str] = []
    if uid is not None:
        if md_root is not None and (md_root / uid.hex).exists():
            shutil.rmtree(md_root / uid.hex, ignore_errors=True)
            left.append("MD folder")
        if adapters is not None and (adapters / str(uid)).exists():
            shutil.rmtree(adapters / str(uid), ignore_errors=True)
            left.append("adapter folder")
    for label, query, params in (
        ("account row", "DELETE FROM app_user WHERE id = %s", (uid,)),
        ("account row (by email)", "DELETE FROM app_user WHERE email_lower = %s", (email,)),
        ("deletion_request row", "DELETE FROM deletion_request WHERE owner_id = %s", (uid,)),
    ):
        if uid is None and "id = %s" in query:
            continue
        try:
            if conn.execute(query, params).rowcount and label != "deletion_request row":
                left.append(label)
        except psycopg.Error as exc:
            print(f"WARN  cleanup of {label} failed ({type(exc).__name__})", file=sys.stderr)
    return left


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--base-url",
        default=os.environ.get("METIS_DRILL_BASE_URL"),
        help="API root, e.g. https://HOST/api (through the proxy) or http://app:8000",
    )
    ap.add_argument(
        "--admin-db-url",
        default=os.environ.get("METIS_DRILL_ADMIN_DATABASE_URL"),
        help="owner/superuser libpq URL (creates and inspects the throwaway account)",
    )
    ap.add_argument(
        "--md-root",
        default=os.environ.get("METIS_MD_ROOT"),
        help="MD jobs volume (writable) to test folder removal",
    )
    ap.add_argument("--lead-adapters-dir", help="STUDIO_CACHE_DIR/adapters, only when Lead Studio is enabled")
    ap.add_argument(
        "--backup-dir", default=os.environ.get("METIS_BACKUP_DIR"), help="report backups older than 30 days"
    )
    ap.add_argument(
        "--md-retention-ok",
        action="store_true",
        help="treat surviving MD folders as a warning (retention accepted)",
    )
    args = ap.parse_args(argv)
    if not args.base_url or not args.admin_db_url:
        print(
            "error: --base-url and --admin-db-url (or METIS_DRILL_BASE_URL / METIS_DRILL_ADMIN_DATABASE_URL) are required",
            file=sys.stderr,
        )
        return 2
    chk = Check()
    try:
        run(args, chk)
    except (psycopg.Error, OSError, KeyError, ValueError) as exc:
        chk.add("FAIL", "drill aborted", f"{type(exc).__name__}: {str(exc)[:200]}")
    print(
        "RESULT: "
        + ("FAILED" if chk.failed else "PASSED")
        + f" ({sum(r[0] == 'PASS' for r in chk.rows)} passed, {sum(r[0] == 'FAIL' for r in chk.rows)} failed, {sum(r[0] == 'WARN' for r in chk.rows)} warnings)"
    )
    return 1 if chk.failed else 0


if __name__ == "__main__":
    sys.exit(main())
