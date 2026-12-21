"""The image, compose file, docs and licence files carry the QSAR feature (no RDKit needed)."""

from __future__ import annotations

import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
OPS = (ROOT / "docs/OPERATIONS.md").read_text()
COMPOSE = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())
APP_ENV = COMPOSE["services"]["app"]["environment"]
SETTINGS = ("METIS_ENABLE_QSAR", "METIS_QSAR_ROOT", "METIS_QSAR_FETCH", "METIS_QSAR_DEBUG")
RL = (
    "METIS_ACCOUNTS_RL_QSAR_USER",
    "METIS_ACCOUNTS_RL_QSAR_PREDICT_USER",
    "METIS_ACCOUNTS_RL_QSAR_FETCH_USER",
)


def test_every_qsar_setting_is_documented_passed_through_and_used_by_code():
    code = "\n".join(p.read_text() for p in (ROOT / "backend").rglob("*.py"))
    for name in SETTINGS:
        assert f"`{name}`" in OPS, name  # documented
        assert name in APP_ENV, name  # reaches the app container
        assert name in code, name  # and the code reads it
    for name in RL:
        assert name in APP_ENV, name
    # the other direction: every METIS_QSAR_* / METIS_ENABLE_QSAR the code reads is documented
    used = set(re.findall(r"METIS_(?:QSAR_[A-Z]+|ENABLE_QSAR)", code))
    internal = {
        "METIS_QSAR_THREADS",
        "METIS_QSAR_MEM",
        "METIS_QSAR_CPU",
        "METIS_QSAR_FSIZE",
    }  # parent -> child only
    assert used - internal <= set(SETTINGS), used - internal - set(SETTINGS)


def test_documented_rate_limit_defaults_equal_the_code_defaults():
    from backend.accounts.config import AccountsConfig

    a = AccountsConfig()
    assert (a.rl_qsar_user, a.rl_qsar_predict_user, a.rl_qsar_fetch_user) == (
        (10, 3600),
        (60, 900),
        (5, 3600),
    )
    for name, default in zip(RL, ("[10,3600]", "[60,900]", "[5,3600]"), strict=True):
        assert default in APP_ENV[name]
    assert "default 10 per 3600 s" in OPS and "default 60 per 900 s" in OPS and "default 5 per 3600 s" in OPS


def test_the_feature_is_off_by_default_everywhere():
    assert APP_ENV["METIS_ENABLE_QSAR"].endswith(":-0}")
    assert APP_ENV["METIS_QSAR_FETCH"].endswith(":-}")  # unset: fetching is off


def test_app_and_maintenance_share_the_qsar_volume_and_it_is_declared():
    assert "qsarjobs:/var/lib/metis/qsar" in COMPOSE["services"]["app"]["volumes"]
    maint = COMPOSE["services"]["maintenance"]
    assert "qsarjobs:/var/lib/metis/qsar" in maint["volumes"] and "METIS_QSAR_ROOT" in maint["environment"]
    assert "qsarjobs" in COMPOSE["volumes"]
    assert "METIS_SECRET_KEY" not in maint["environment"]  # the purge still gets no secrets


def test_the_image_contains_qsarkit_and_a_writable_job_folder():
    docker = (ROOT / "deploy/Dockerfile").read_text()
    assert re.search(r"^COPY .*qsarkit/ /app/qsarkit/", docker, re.M)
    assert "/var/lib/metis/qsar" in docker and "chown 10001:10001" in docker
    assert (ROOT / "qsarkit/LICENSE").is_file()


def test_requirements_carry_the_dependencies_and_never_the_broken_rdkit():
    req = (ROOT / "requirements.txt").read_text()
    for pkg in ("pandas", "scikit-learn", "scipy", "matplotlib", "joblib", "numpy", "rdkit"):
        assert re.search(rf"^{pkg}==\d", req, re.M), pkg
    for f in ("requirements.txt", "admet/requirements.txt", "requirements-md.txt"):
        for line in (ROOT / f).read_text().splitlines():
            if line.strip().startswith("rdkit"):
                assert "2026.9.3" not in line.split("#")[0], f
    assert "2026.9.3" in req  # the reason is written next to the pin


def test_licence_files_and_rows():
    lic = (ROOT / "qsarkit/LICENSE").read_text()
    assert lic.startswith("MIT License") and "Copyright (c) 2026 Adithya Rao" in lic
    rows = (ROOT / "docs/LICENSES.md").read_text()
    for needle in (
        "qsarkit",
        "CC BY-SA 3.0",
        "scikit-learn 1.9.1",
        "pandas 3.1.2",
        "joblib 1.6.0",
        "matplotlib 3.11.2",
        "Share-alike",
    ):
        assert needle in rows or needle.lower() in rows.lower(), needle
    assert "counsel" in rows


def test_docs_describe_the_feature():
    tm = (ROOT / "docs/THREAT_MODEL.md").read_text()
    for needle in ("QSAR", "model.joblib", "SHA-256", "never deserialised", "CC BY-SA 3.0"):
        assert needle in tm, needle
    assert "## QSAR models" in (ROOT / "docs/TRACEABILITY.md").read_text()
    assert "## QSAR limits" in OPS and "`qsar_jobs`" in OPS
