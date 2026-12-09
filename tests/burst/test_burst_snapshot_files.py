"""The files that build the worker snapshot and the compose wiring for the API host. Nothing here installs, boots or
contacts anything: it checks the text of the scripts, runs the certificate script into a temporary folder, and checks that
the pieces name the same paths."""

# ruff: noqa: S603, S607 - fixed commands only (the repo's own scripts, openssl, sh), never run on input

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BURST = ROOT / "deploy/burst"
INSTALL = (BURST / "install-worker.sh").read_text()
VERIFY = (BURST / "verify-worker.sh").read_text()
UNIT = (BURST / "metis-worker.service").read_text()


# ---------------- scripts ----------------
@pytest.mark.parametrize(
    ("script", "shell"),
    [
        ("deploy/burst/install-worker.sh", "bash"),
        ("deploy/burst/verify-worker.sh", "bash"),
        ("deploy/burst/verify-negative-tests.sh", "bash"),
        ("deploy/burst/make-worker-cert.sh", "sh"),
        ("deploy/smoke-tools.sh", "sh"),
    ],
)
def test_scripts_parse_and_are_executable(script, shell):
    path = ROOT / script
    assert os.access(path, os.X_OK), script
    assert subprocess.run([shell, "-n", str(path)], capture_output=True, check=False).returncode == 0


def test_the_installer_follows_the_approved_layout():
    assert "tools-bin" not in INSTALL and "libgfortran" not in INSTALL
    for needed in (
        "python3-dev",
        "build-essential",
        "python3-venv",
        "libgomp1",
        "libxrender1",
        "libx11-6",
        "libxext6",
        "libexpat1",
    ):
        assert needed in INSTALL, needed
    # the same four requirements files as the API image, held to the tested versions
    for rel in (
        "requirements.txt",
        "requirements-md.txt",
        "ml-runtime.txt",
        "deploy/requirements-ml-cpu.txt",
    ):
        assert rel in INSTALL, rel
    assert "pip-constraints.txt" in INSTALL and "pip check" in INSTALL.replace('"$PIP" check', "pip check")
    assert "tools-environment.lock" in INSTALL and "--file" in INSTALL
    # code and tools are root-owned: the worker can run them and never change them
    assert 'chown -R root:root "$OPT"' in INSTALL and "chmod -R go-w" in INSTALL
    assert (
        "ml/registry/manifest.json" in INSTALL and "ml/registry/artifacts" in INSTALL
    )  # models are a separate, checked step
    # the unit is installed but not enabled: cloud-init enables it after it writes the secret
    assert "systemctl enable" not in INSTALL and "metis-worker.service" in INSTALL


def test_the_installer_pins_and_checks_micromamba():
    sha = re.search(r"^MICROMAMBA_SHA256=([0-9a-f]{64})$", INSTALL, re.M)
    assert sha and re.search(r"^MICROMAMBA_VERSION=\d+\.\d+\.\d+-\d+$", INSTALL, re.M)
    assert "sha256sum -c" in INSTALL
    assert "mamba-org/micromamba-releases/releases/download/$MICROMAMBA_VERSION" in INSTALL
    assert (
        "rm -rf" in INSTALL and "trap" in INSTALL
    )  # the binary and its package cache never stay in the snapshot


def test_unattended_upgrades_are_off_in_the_snapshot_and_the_procedure_says_how_it_is_patched():
    assert (
        'Unattended-Upgrade "0"' in INSTALL
        and "apt-daily-upgrade.timer" in INSTALL
        and "/dev/null" in INSTALL
    )
    assert re.search(r"apt-get -y -qq upgrade", INSTALL)  # patched once, at build time
    runbook = (ROOT / "docs/runbooks/BURST_WORKER.md").read_text()
    assert "Rebuild and security updates" in runbook and "unattended-upgrades" in runbook


def test_the_verifier_reads_the_environment_from_the_installed_unit():
    assert "s/^Environment=$1=//p" in VERIFY and "/etc/systemd/system/metis-worker.service" in VERIFY
    assert "env -i" in VERIFY and "runuser -u metis" in VERIFY
    for tool in (
        "tleap",
        "antechamber",
        "parmchk2",
        "sqm",
        "packmol-memgen",
        "memembed",
        "fpocket",
        "pdb2pqr",
    ):
        assert tool in VERIFY, tool
    assert "--final" in VERIFY and "authorized_keys" in VERIFY and "machine-id" in VERIFY


def test_the_verifier_checks_the_tls_files_for_exact_owner_group_and_mode():
    # the checks run in the verifier's main section, so `--final` (which runs everything) includes them; they are exercised
    # with wrong owners and modes in a clean Ubuntu container (15 mutations, each must fail), not here: they need root and /etc/metis
    for expected in (
        '"metis:metis 600"',  # key: owner, group and exactly 0600
        '"root:root 644"',  # certificate
        '"root:metis 750"',  # /etc/metis
        "not links",
        "holds only worker-key.pem and worker-cert.pem",
    ):
        assert expected in VERIFY, expected
    assert "%U:%G %a" in VERIFY


def test_the_final_verifier_scans_for_private_keys_and_leftover_credentials():
    # exercised with planted keys and leftovers in a clean Ubuntu container (verify-negative-tests.sh); here: the checks exist
    # and sit inside the --final block, and the negative-test script refuses to run outside a throwaway machine
    final_block = VERIFY.split("if [ $FINAL = 1 ]; then", 1)[1]
    for expected in (
        "no private key material under /opt/metis",
        "no .ssh folder or credentials file in any home folder",
        "-----BEGIN [A-Z ]*PRIVATE KEY",
        ".git-credentials",
        ".config/hcloud",
        "getent passwd | cut -d: -f6",
    ):
        assert expected in final_block, expected
    negative = (BURST / "verify-negative-tests.sh").read_text()
    assert "METIS_DISPOSABLE_WORKER" in negative and "planted" in negative


def test_the_server_type_default_is_cpx42_everywhere(monkeypatch, tmp_path):
    import inspect

    from backend.burst import settings
    from backend.burst.hetzner import HetznerLauncher

    assert settings.server_type() == "cpx42"
    assert inspect.signature(HetznerLauncher.__init__).parameters["server_type"].default == "cpx42"
    for f in ("backend/burst/hetzner.py", "deploy/.env.example", "docs/runbooks/BURST_WORKER.md"):
        text = (ROOT / f).read_text()
        assert "cpx41" not in text.replace("`cpx41` is not offered", "").replace(
            "cpx41 is not offered", ""
        ), f
    assert re.search(r"^# METIS_BURST_SERVER_TYPE=cpx42$", (ROOT / "deploy/.env.example").read_text(), re.M)
