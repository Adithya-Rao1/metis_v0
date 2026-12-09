"""The worker certificate script: it makes a strict, valid, single-certificate trust anchor, never overwrites a key, and the
certificate it makes is accepted by the API's startup check while the key (alone or pasted beside the certificate) is refused.
Runs the script into a temporary folder; nothing is installed or contacted."""

# ruff: noqa: S603, S607 - fixed commands only (the repo's own script, openssl, sh), never run on input

import re
import shutil
import socket
import ssl
import stat
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BURST = ROOT / "deploy/burst"

needs_openssl = pytest.mark.skipif(not shutil.which("openssl"), reason="needs the openssl binary")


def _make_cert(folder: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", str(BURST / "make-worker-cert.sh"), str(folder)],
        capture_output=True,
        text=True,
        check=False,
    )


@needs_openssl
def test_the_certificate_script_makes_a_strict_valid_single_certificate_trust_anchor(tmp_path):
    out = _make_cert(tmp_path / "etc-metis")
    assert out.returncode == 0, out.stderr
    key, cert = tmp_path / "etc-metis/worker-key.pem", tmp_path / "etc-metis/worker-cert.pem"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600 and stat.S_IMODE(cert.stat().st_mode) == 0o644
    text = subprocess.run(
        ["openssl", "x509", "-in", str(cert), "-noout", "-text"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "DNS:metis-worker" in text and "CA:TRUE" in text and "TLS Web Server Authentication" in text
    assert "Digital Signature" in text and "Key Encipherment" in text and "Public-Key: (3072 bit)" in text
    assert re.search(r"X509v3 Basic Constraints: critical", text)
    assert "PRIVATE KEY" not in cert.read_text() and "PRIVATE KEY" in key.read_text()
    assert str(key) not in out.stdout.replace(
        "private key: " + str(key), ""
    )  # the key's path is only named, never its contents
    # the same check Python 3.13 makes by default: strict verification, name checked, certificate as the only trust anchor
    srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.load_cert_chain(cert, key)
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)
    threading.Thread(
        target=lambda: srv.wrap_socket(lsock.accept()[0], server_side=True).close(), daemon=True
    ).start()
    ctx = ssl.create_default_context(cafile=str(cert))
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    with socket.create_connection(lsock.getsockname(), timeout=5) as raw:
        ctx.wrap_socket(raw, server_hostname="metis-worker").close()
    lsock.close()


@needs_openssl
def test_the_certificate_script_never_overwrites_an_existing_key(tmp_path):
    assert _make_cert(tmp_path).returncode == 0
    before = (tmp_path / "worker-key.pem").read_bytes()
    again = _make_cert(tmp_path)
    assert again.returncode != 0 and "refusing" in again.stderr
    assert (tmp_path / "worker-key.pem").read_bytes() == before


@needs_openssl
def test_the_app_accepts_the_generated_certificate_and_refuses_the_key_and_a_bundle_of_both(
    tmp_path, monkeypatch
):
    from backend.burst import settings

    assert _make_cert(tmp_path).returncode == 0
    cert, key = tmp_path / "worker-cert.pem", tmp_path / "worker-key.pem"
    for name in ("MODE", "WORKER_URL", "SECRET", "CA_FILE"):
        monkeypatch.delenv(f"METIS_BURST_{name}", raising=False)
    monkeypatch.setenv("METIS_BURST_CA_FILE", str(cert))
    assert settings.ca_file() == str(cert)  # the real certificate passes
    for bad in (key.read_text(), cert.read_text() + key.read_text(), key.read_text() + cert.read_text()):
        pasted = tmp_path / "pasted.pem"
        pasted.write_text(bad)
        monkeypatch.setenv("METIS_BURST_CA_FILE", str(pasted))
        with pytest.raises(settings.BurstConfigError, match="private key"):
            settings.ca_file()
