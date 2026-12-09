"""The API host's compose wiring for burst compute: the worker's public certificate (one file, never the folder and never
the key), the manifest folder and the boot-counter volume, and the files that must never carry a private key. Reads text only;
nothing is started."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())
DOCKERFILE = (ROOT / "deploy/Dockerfile").read_text()
UNIT = (ROOT / "deploy/burst/metis-worker.service").read_text()


def test_no_private_key_in_the_repository_or_in_any_environment_file():
    pat = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
    skip = {".git", "node_modules", ".venv"}
    for path in ROOT.rglob("*"):
        if (
            path.is_file()
            and not (skip & set(path.relative_to(ROOT).parts))
            and path.suffix
            in {".pem", ".key", ".env", ".example", ".yml", ".yaml", ".md", ".service", ".sh", ".txt"}
        ):
            assert not pat.search(path.read_text(errors="ignore")), path
    env_example = (ROOT / "deploy/.env.example").read_text()
    assert "worker-key" not in env_example and "PRIVATE" not in env_example
    assert "worker-key" not in UNIT.replace(
        "--ssl-keyfile /etc/metis/worker-key.pem", ""
    )  # only the path, in ExecStart
    hetzner_py = (ROOT / "backend/burst/hetzner.py").read_text()
    assert (
        "METIS_BURST_SECRET=" in hetzner_py and "key.pem" not in hetzner_py
    )  # cloud-init user data carries the secret only


@pytest.mark.parametrize("folder", ["burst-ca", "registry"])
def test_the_mounted_folders_commit_nothing_but_their_readme(folder):
    ignore = (ROOT / "deploy" / folder / ".gitignore").read_text().splitlines()
    rules = [ln for ln in ignore if ln and not ln.startswith("#")]
    assert rules == ["*", "!.gitignore", "!README.md"]


APP = COMPOSE["services"]["app"]


def test_the_app_mounts_the_public_certificate_the_state_volume_and_the_manifest():
    vols = APP["volumes"]
    cert = [v for v in vols if isinstance(v, dict) and v.get("target") == "/etc/metis/burst/worker-cert.pem"]
    assert cert == [  # one file, read-only, and a missing file fails `up` instead of becoming a directory
        {
            "type": "bind",
            "source": "./burst-ca/worker-cert.pem",
            "target": "/etc/metis/burst/worker-cert.pem",
            "read_only": True,
            "bind": {"create_host_path": False},
        }
    ]
    assert not any("burst-ca" in v for v in vols if isinstance(v, str))  # the folder itself is never mounted
    assert "./registry:/etc/metis/registry:ro" in vols
    assert "burststate:/var/lib/metis/burst" in vols and "burststate" in COMPOSE["volumes"]
    env = APP["environment"]
    assert env["METIS_BURST_STATE_DIR"] == "${METIS_BURST_STATE_DIR:-/var/lib/metis/burst}"
    assert env["METIS_REGISTRY_DIR"] == "${METIS_REGISTRY_DIR:-/etc/metis/registry}"
    assert APP["read_only"] is True  # which is why the counter needs its own volume
    # nothing else mounts the certificate, and no service gets the key
    for name, svc in COMPOSE["services"].items():
        for v in svc.get("volumes", []):
            assert "worker-key" not in str(v) and not (name != "app" and "burst-ca" in str(v)), (name, v)


def test_the_image_creates_the_state_folder_for_the_app_user():
    assert re.search(r"mkdir -p [^\n]*/var/lib/metis/burst", DOCKERFILE)
    assert re.search(r"chown 10001:10001 [^\n]*/var/lib/metis/burst", DOCKERFILE)


def test_compose_points_the_fpocket_default_at_the_real_tools_directory():
    assert APP["environment"]["METIS_FPOCKET"] == "${METIS_FPOCKET:-/opt/tools/bin/fpocket}"
    assert "metis-tools" not in (ROOT / "deploy/docker-compose.yml").read_text()


def test_env_example_documents_the_mounted_certificate_and_manifest():
    env_example = (ROOT / "deploy/.env.example").read_text()
    assert re.search(r"^# METIS_BURST_CA_FILE=/etc/metis/burst/worker-cert\.pem$", env_example, re.M)
    assert "METIS_REGISTRY_DIR" in env_example
