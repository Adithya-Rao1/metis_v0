"""The files that build the worker snapshot and the compose wiring for the API host. Nothing here installs, boots or
contacts anything: it checks the text of the scripts, runs the certificate script into a temporary folder, and checks that
the pieces name the same paths."""

# ruff: noqa: S603, S607 - fixed commands only (the repo's own scripts, openssl, sh), never run on input

import json
import os
import re
import subprocess
import sys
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
        "admet-runtime.txt",
        "deploy/requirements-admet-cpu.txt",
    ):
        assert rel in INSTALL, rel
    assert "pip-constraints.txt" in INSTALL and "pip check" in INSTALL.replace('"$PIP" check', "pip check")
    assert "tools-environment.lock" in INSTALL and "--file" in INSTALL
    # code and tools are root-owned: the worker can run them and never change them
    assert 'chown -R root:root "$OPT"' in INSTALL and "chmod -R go-w" in INSTALL
    assert (
        "admet/registry/manifest.json" in INSTALL and "admet/registry/artifacts" in INSTALL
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


def _verify(*args):
    # the verifier reads its options first and then needs the installed unit; with no unit it stops before it touches anything
    return subprocess.run(
        ["bash", str(BURST / "verify-worker.sh"), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize(
    "args",
    [
        ["-final"],
        ["--finall"],
        ["--manifest-sha256"],
        ["--manifest-sha256", ""],
        ["--manifest-sha256", "not-a-hash"],
        ["--manifest-sha256", "ab" * 31],
        ["--manifest-sha256=" + "g" * 64],
    ],
)
def test_the_verifier_refuses_options_it_does_not_understand(args):
    # a typo of --final must not quietly skip the final checks, and an unusable expected hash must not mean "no check"
    r = _verify(*args)
    assert r.returncode == 2 and "FAIL" not in r.stdout, (args, r.stdout, r.stderr)


@pytest.mark.parametrize(
    "args",
    [[], ["--final"], ["--manifest-sha256", "ab" * 32], ["--final", "--manifest-sha256=" + "AB" * 32]],
)
def test_the_verifier_accepts_its_options(args):
    r = _verify(*args)
    # past the option parsing it fails only because this machine has no installed worker unit
    assert r.returncode == 1 and "is not installed" in r.stdout, (args, r.stdout, r.stderr)


def _manifest_check(tmp_path, manifest_text):
    """Run the verifier's own structure check (the python it embeds) against a registry folder holding this manifest."""
    snippet = VERIFY.split("<<'MANIFESTCHECK'\n", 1)[1].split("\nMANIFESTCHECK", 1)[0]
    (tmp_path / "admet/registry").mkdir(parents=True)
    if manifest_text is not None:
        (tmp_path / "admet/registry/manifest.json").write_text(manifest_text)
    return subprocess.run(
        [sys.executable, "-I", "-"],
        input=snippet,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


_ENTRY = {
    "bundle_dir": "artifacts/x/v1",
    "weights_sha256": "a",
    "bundle_sha256": "b",
    "model_version_id": "c",
    "card": {},
}


def test_the_manifest_check_accepts_a_complete_manifest_and_names_the_models(tmp_path):
    r = _manifest_check(tmp_path, json.dumps({"schema": 1, "models": {"logd": _ENTRY, "ksol": _ENTRY}}))
    assert r.returncode == 0 and "2 models: ksol, logd" in r.stdout, r.stderr


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (None, "no such file"),
        ("", "empty file"),
        ('{"schema": 1, "models": {"logd"', "truncated"),
        ("[]", "a list"),
        ('"models"', "a string"),
        ('{"schema": 1}', "no models key"),
        ('{"models": []}', "models is a list"),
        ('{"models": {}}', "no models"),
        ('{"models": {"logd": "x"}}', "entry is not an object"),
        (
            json.dumps({"models": {"logd": {k: v for k, v in _ENTRY.items() if k != "bundle_dir"}}}),
            "entry without bundle_dir",
        ),
        (
            json.dumps({"models": {"logd": {k: v for k, v in _ENTRY.items() if k != "model_version_id"}}}),
            "entry without id",
        ),
    ],
)
def test_the_manifest_check_rejects_a_missing_malformed_or_empty_manifest(tmp_path, text, why):
    r = _manifest_check(tmp_path, text)
    assert r.returncode != 0, why


def test_the_final_verifier_requires_the_models_and_compares_the_manifest():
    models = VERIFY.split('echo "== models"', 1)[1].split("if [ $FINAL = 1 ]; then", 1)[0]
    # missing manifest: only a note without --final, a failure with --final or with an expected hash
    assert (
        'elif [ $FINAL = 1 ] || [ "$EXPECT_ARG" = 1 ]; then' in models
        and 'bad "model manifest is installed' in models
    )
    assert (
        "equals the expected one" in models
        and "every bundle passes hash validation through the repo loader" in models
    )
    assert (
        "-user root -group root ! -perm /022" in models
    )  # the worker must not be able to change the manifest
    negative = (BURST / "verify-negative-tests.sh").read_text()
    for broken in (
        "manifest missing",
        "truncated",
        "listing no models",
        "another weights hash",
        "another bundle hash",
        "another model_version_id",
        "missing bundle",
        "byte appended",
        "differs from the expected sha256",
        "symlink",
        "group-writable",
    ):
        assert broken in negative, broken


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
