# ruff: noqa: S603, S607
"""deploy/postgres/{gen-certs.sh,pg_hba.conf}. LIMITS, stated plainly: the Postgres build shipped by pgserver (the only server
available here) is compiled WITHOUT SSL, so a real `sslmode=verify-full` login could not be exercised. What is tested:
  * the certificate script's output with openssl and a real TLS handshake (Python ssl, hostname check = what verify-full does);
  * pg_hba.conf parses without errors on a real server, plaintext network logins are rejected by it, the socket still works;
  * the provisioned application role is not privileged.
UNVERIFIED: hostssl + scram-sha-256 success path, ssl_min_protocol_version, key ownership by the postgres uid in the container."""

from __future__ import annotations

import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path

import psycopg
import pytest

from backend.core.migrate import apply_migrations

ROOT = Path(__file__).resolve().parents[2]


def _bin() -> Path:
    import pgserver

    return Path(pgserver.__file__).parent / "pginstall" / "bin"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def gen(tls: Path, ca: Path, **extra: str) -> None:
    env = {**os.environ, "TLS_DIR": str(tls), "CA_DIR": str(ca), "PG_HOSTS": "postgres,localhost", **extra}
    subprocess.run(
        ["sh", str(ROOT / "deploy/postgres/gen-certs.sh")], env=env, check=True, capture_output=True
    )


@pytest.fixture
def certs():
    base = Path(tempfile.mkdtemp(prefix="pc", dir="/tmp"))
    gen(base / "tls", base / "ca")
    yield base
    shutil.rmtree(base, ignore_errors=True)


def test_certificate_chain_names_and_permissions(certs):
    tls, ca = certs / "tls", certs / "ca"
    r = subprocess.run(
        ["openssl", "verify", "-CAfile", str(ca / "ca.crt"), str(tls / "server.crt")],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    text = subprocess.run(
        ["openssl", "x509", "-in", str(tls / "server.crt"), "-noout", "-text"], capture_output=True, text=True
    ).stdout
    assert "DNS:postgres" in text and "DNS:localhost" in text and "CA:FALSE" in text
    assert oct((tls / "server.key").stat().st_mode & 0o777) == "0o600"
    assert [p.name for p in ca.iterdir()] == ["ca.crt"]  # the CA key stays in the server-only volume


def test_a_client_verifying_the_hostname_against_the_ca_completes_a_handshake(certs):
    tls, ca = certs / "tls", certs / "ca"
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    srv_ctx.load_cert_chain(str(tls / "server.crt"), str(tls / "server.key"))
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(2)
    port = lsock.getsockname()[1]

    def serve():
        for _ in range(2):
            conn, _addr = lsock.accept()
            try:
                with srv_ctx.wrap_socket(conn, server_side=True) as s:
                    s.recv(1)
            except (ssl.SSLError, OSError):
                pass

    threading.Thread(target=serve, daemon=True).start()
    ok = ssl.create_default_context(cafile=str(ca / "ca.crt"))
    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
        ok.wrap_socket(raw, server_hostname="postgres") as s,
    ):
        assert s.version() in ("TLSv1.2", "TLSv1.3")
        s.send(b"x")
    bad = ssl.create_default_context(cafile=str(ca / "ca.crt"))
    with (
        pytest.raises(ssl.SSLCertVerificationError),
        socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
    ):
        bad.wrap_socket(raw, server_hostname="some-other-host")
    lsock.close()


def test_script_is_idempotent_and_reissues_the_server_cert_under_the_same_ca(certs):
    tls, ca = certs / "tls", certs / "ca"
    crt, cacrt = (tls / "server.crt").read_bytes(), (ca / "ca.crt").read_bytes()
    gen(tls, ca)
    assert (tls / "server.crt").read_bytes() == crt  # still valid: untouched
    gen(tls, ca, RENEW_DAYS="9999")  # "expires within 9999 days": forces a renewal
    assert (tls / "server.crt").read_bytes() != crt
    assert (ca / "ca.crt").read_bytes() == cacrt  # clients that pinned the CA keep working
    r = subprocess.run(
        ["openssl", "verify", "-CAfile", str(ca / "ca.crt"), str(tls / "server.crt")], capture_output=True
    )
    assert r.returncode == 0


def test_script_rejects_an_empty_host_list(certs):
    shutil.rmtree(certs / "tls")
    env = {**os.environ, "TLS_DIR": str(certs / "tls"), "CA_DIR": str(certs / "ca"), "PG_HOSTS": ","}
    assert (
        subprocess.run(
            ["sh", str(ROOT / "deploy/postgres/gen-certs.sh")], env=env, capture_output=True
        ).returncode
        != 0
    )


@pytest.fixture(scope="module")
def hba_pg():
    base = Path(tempfile.mkdtemp(prefix="ph", dir="/tmp"))
    data, sock = base / "data", base / "s"
    sock.mkdir()
    hba = base / "pg_hba.conf"
    text = (ROOT / "deploy/postgres/pg_hba.conf").read_text()
    assert "172.28.80.0/24" in text
    hba.write_text(re.sub(r"172\.28\.80\.0/24", "127.0.0.1/32", text))
    b = _bin()
    subprocess.run(
        [
            str(b / "initdb"),
            "-D",
            str(data),
            "-U",
            "metis_owner",
            "--auth-host=scram-sha-256",
            "--auth-local=trust",
        ],
        check=True,
        capture_output=True,
    )
    port = _free_port()
    opts = f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={sock} -c hba_file={hba} -c password_encryption=scram-sha-256"
    subprocess.run(
        [str(b / "pg_ctl"), "-D", str(data), "-o", opts, "-l", str(base / "log"), "-w", "start"],
        check=True,
        capture_output=True,
    )
    try:
        uri = f"postgresql://metis_owner@/postgres?host={sock}&port={port}"
        with psycopg.connect(uri, autocommit=True) as c:
            c.execute("CREATE DATABASE metis")
        owner_uri = f"postgresql://metis_owner@/metis?host={sock}&port={port}"
        apply_migrations(owner_uri)
        subprocess.run(
            ["sh", str(ROOT / "deploy/ops/provision-db-roles.sh")],
            env={
                **os.environ,
                "METIS_APP_DB_PASSWORD": "app pw/1",
                "METIS_BACKUP_DB_PASSWORD": "bk-pw",
                "METIS_ADMIN_DSN": owner_uri,
                "PSQL": str(b / "psql"),
            },
            check=True,
            capture_output=True,
        )
        yield {"port": port, "owner": owner_uri}
    finally:
        subprocess.run(
            [str(b / "pg_ctl"), "-D", str(data), "-m", "immediate", "stop"], check=False, capture_output=True
        )
        shutil.rmtree(base, ignore_errors=True)


def test_hba_file_parses_with_no_errors_and_only_scram_over_ssl_is_accepted(hba_pg):
    with psycopg.connect(hba_pg["owner"]) as c:
        rows = c.execute(
            "SELECT line_number, type, auth_method, error FROM pg_hba_file_rules ORDER BY line_number"
        ).fetchall()
    # on this SSL-less build hostssl lines are flagged 'cannot match'; that is the only error tolerated
    assert rows and all(
        r[3] is None or (r[1] == "hostssl" and "SSL is not supported" in r[3]) for r in rows
    ), rows
    types = [(r[1], r[2]) for r in rows]
    assert types[0] == ("local", "trust")
    ssl_methods = {m for t, m in types if t == "hostssl"}
    assert ssl_methods == {"scram-sha-256"}
    assert ("hostnossl", "reject") in types and types[-1] == ("host", "reject")
    assert {m for t, m in types if t != "local"} == {
        "scram-sha-256",
        "reject",
    }  # no trust/md5/password on the network
    first_reject = next(k for k, (t, m) in enumerate(types) if m == "reject")
    assert all(
        t == "hostssl" for t, m in types[1:first_reject]
    )  # every accepting network rule precedes the rejects


@pytest.mark.parametrize("sslmode", ["disable", "prefer"])
def test_plaintext_network_login_is_rejected_even_with_the_right_password(hba_pg, sslmode):
    with pytest.raises(psycopg.OperationalError, match="pg_hba.conf"):
        psycopg.connect(
            host="127.0.0.1",
            port=hba_pg["port"],
            user="metis_app_login",
            password="app pw/1",
            dbname="metis",
            sslmode=sslmode,
            connect_timeout=5,
        )


def test_provisioned_app_role_is_unprivileged_and_scram_hashed(hba_pg):
    with psycopg.connect(hba_pg["owner"]) as c:
        sup, bypass, cdb, crole = c.execute(
            "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname='metis_app_login'"
        ).fetchone()
        assert (sup, bypass, cdb, crole) == (False, False, False, False)
        assert c.execute("SELECT pg_has_role('metis_app_login', 'metis_app', 'member')").fetchone()[0] is True
        bk = c.execute(
            "SELECT rolsuper, rolbypassrls, rolcreatedb FROM pg_roles WHERE rolname='metis_backup'"
        ).fetchone()
        assert bk == (False, True, True)
        hashes = c.execute(
            "SELECT left(rolpassword, 14) FROM pg_authid WHERE rolname IN ('metis_app_login', 'metis_backup')"
        ).fetchall()
        assert hashes == [("SCRAM-SHA-256$",)] * 2


def test_provisioning_twice_rotates_the_password_and_never_loosens_a_role(hba_pg):
    env = {
        **os.environ,
        "METIS_APP_DB_PASSWORD": "rotated",
        "METIS_BACKUP_DB_PASSWORD": "bk2",
        "METIS_ADMIN_DSN": hba_pg["owner"],
        "PSQL": str(_bin() / "psql"),
    }
    assert (
        subprocess.run(
            ["sh", str(ROOT / "deploy/ops/provision-db-roles.sh")], env=env, capture_output=True
        ).returncode
        == 0
    )
    with psycopg.connect(hba_pg["owner"]) as c:
        c.execute("ALTER ROLE metis_app_login SUPERUSER")
        c.commit()
    assert (
        subprocess.run(
            ["sh", str(ROOT / "deploy/ops/provision-db-roles.sh")], env=env, capture_output=True
        ).returncode
        == 0
    )  # re-run repairs it
    with psycopg.connect(hba_pg["owner"]) as c:
        assert (
            c.execute("SELECT rolsuper FROM pg_roles WHERE rolname='metis_app_login'").fetchone()[0] is False
        )


def test_provisioning_needs_both_passwords():
    env = {k: v for k, v in os.environ.items() if not k.startswith("METIS_")}
    r = subprocess.run(
        ["sh", str(ROOT / "deploy/ops/provision-db-roles.sh")], env=env, capture_output=True, text=True
    )
    assert r.returncode != 0 and "METIS_APP_DB_PASSWORD" in r.stderr
