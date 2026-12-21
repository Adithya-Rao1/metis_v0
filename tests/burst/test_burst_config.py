"""Startup validation (mode-aware), the TLS name default, the model-version check and the worker unit and tools file."""

import re
from pathlib import Path

import pytest
from burst_support import CERT_PEM, SECRET, FakeRegistry, LiveServer, fake_md_run, version_id, write_manifest

from backend.burst import launcher as lz
from backend.burst import runtime, settings
from backend.burst.client import BurstClient
from backend.burst.launcher import BurstError, FakeLauncher
from backend.burst.remote_registry import RemoteModelRegistry
from backend.burst.worker_service import create_worker_app

ROOT = Path(__file__).resolve().parents[2]
VARS = [
    *("MODE", "SECRET", "WORKER_URL", "HCLOUD_TOKEN", "SNAPSHOT_ID", "FIREWALL_ID", "PORT", "SERVER_TYPE"),
    *(
        "LOCATION",
        "CA_FILE",
        "TLS_NAME",
        "IDLE_S",
        "BOOT_S",
        "MAX_UPTIME_S",
        "MAX_BOOTS_PER_DAY",
        "STATE_DIR",
    ),
]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for v in VARS:
        monkeypatch.delenv(f"METIS_BURST_{v}", raising=False)
    lz.reset_launcher()
    runtime.reset()
    yield
    lz.reset_launcher()
    runtime.reset()


@pytest.fixture
def ca(tmp_path, monkeypatch):
    """A readable certificate file; also the manifest folder, since hetzner mode needs both."""
    f = tmp_path / "worker-cert.pem"
    f.write_text(CERT_PEM)
    write_manifest(tmp_path)
    monkeypatch.setenv("METIS_REGISTRY_DIR", str(tmp_path))
    return str(f)


def env(monkeypatch, **kw):
    for k, v in kw.items():
        monkeypatch.setenv(f"METIS_BURST_{k}", v)


def static(monkeypatch, **extra):
    env(monkeypatch, MODE="static", SECRET=SECRET.decode(), WORKER_URL="http://127.0.0.1:9", **extra)


def hetzner(monkeypatch, ca, **extra):
    env(
        monkeypatch,
        MODE="hetzner",
        SECRET=SECRET.decode(),
        HCLOUD_TOKEN="t",
        SNAPSHOT_ID="42",
        FIREWALL_ID="7",
        CA_FILE=ca,
        **extra,
    )


# ---------------- validation is mode-aware ----------------
def test_off_validates_nothing():
    settings.validate()


def test_static_needs_no_hetzner_values_and_no_certificate(monkeypatch):
    static(monkeypatch)
    settings.validate()  # no token, no snapshot, no CA file
    assert settings.tls_name() is None and settings.ca_file() is None


def test_static_still_checks_what_it_does_use(monkeypatch, tmp_path):
    env(monkeypatch, MODE="static", SECRET=SECRET.decode())
    with pytest.raises(settings.BurstConfigError, match="WORKER_URL"):
        settings.validate()
    static(monkeypatch, CA_FILE=str(tmp_path / "missing.pem"))  # optional, but a path that is set must exist
    with pytest.raises(settings.BurstConfigError, match="CA_FILE"):
        settings.validate()


def test_hetzner_with_everything_set_validates(monkeypatch, ca):
    hetzner(monkeypatch, ca, PORT="8443", SERVER_TYPE="cpx42", LOCATION="nbg1")
    settings.validate()
    assert settings.firewall_id() == 7 and settings.server_type() == "cpx42" and settings.port() == 8443


@pytest.mark.parametrize(
    ("drop", "message"),
    [
        ("HCLOUD_TOKEN", "HCLOUD_TOKEN"),
        ("SNAPSHOT_ID", "SNAPSHOT_ID"),
        ("FIREWALL_ID", "FIREWALL_ID"),
        ("CA_FILE", "CA_FILE"),
        ("SECRET", "SECRET"),
    ],
)
def test_hetzner_refuses_to_start_without_each_required_value(monkeypatch, ca, drop, message):
    hetzner(monkeypatch, ca)
    monkeypatch.delenv(f"METIS_BURST_{drop}")
    with pytest.raises(settings.BurstConfigError, match=message):
        settings.validate()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SNAPSHOT_ID", "abc"),
        ("FIREWALL_ID", "x1"),
        ("FIREWALL_ID", "0"),
        ("FIREWALL_ID", "-3"),
        ("PORT", "80"),
        ("PORT", "99999"),
        ("SERVER_TYPE", "CPX 42"),
        ("LOCATION", "../x"),
        ("CA_FILE", "/nonexistent/worker-cert.pem"),
    ],
)
def test_hetzner_rejects_malformed_values(monkeypatch, ca, name, value):
    hetzner(monkeypatch, ca)
    monkeypatch.setenv(f"METIS_BURST_{name}", value)
    with pytest.raises(settings.BurstConfigError):
        settings.validate()


def test_hetzner_refuses_to_start_without_a_model_manifest(monkeypatch, ca, tmp_path):
    """With no manifest the API host would list no models and could not check what the worker answers with."""
    hetzner(monkeypatch, ca)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("METIS_REGISTRY_DIR", str(empty))
    with pytest.raises(settings.BurstConfigError, match="manifest"):
        settings.validate()
    (empty / "manifest.json").write_text("{not json")
    with pytest.raises(settings.BurstConfigError, match="manifest"):
        settings.validate()
    (empty / "manifest.json").write_text('{"models": {}}')  # present but publishes nothing
    with pytest.raises(settings.BurstConfigError, match="manifest"):
        settings.validate()
    write_manifest(empty)
    settings.validate()


def test_the_manifest_folder_defaults_to_the_code_registry_and_static_mode_does_not_need_it(
    monkeypatch, tmp_path
):
    from admet.registry.registry import REGISTRY_ROOT

    monkeypatch.delenv("METIS_REGISTRY_DIR", raising=False)
    assert settings.registry_manifest() == REGISTRY_ROOT / "manifest.json"
    monkeypatch.setenv("METIS_REGISTRY_DIR", str(tmp_path))
    assert settings.registry_manifest() == tmp_path / "manifest.json"
    static(monkeypatch)
    settings.validate()  # static mode (tests, a hand-run worker) never looks at the manifest


def test_hetzner_mode_cannot_build_a_launcher_without_a_firewall(monkeypatch, ca):
    """The worker listens on every address: no firewall id, no worker, from startup or from the first job."""
    hetzner(monkeypatch, ca)
    monkeypatch.delenv("METIS_BURST_FIREWALL_ID")
    with pytest.raises(settings.BurstConfigError, match="FIREWALL_ID"):
        lz.get_launcher()
    from backend.burst.hetzner import HetznerLauncher

    with pytest.raises(settings.BurstConfigError, match="FIREWALL_ID"):
        HetznerLauncher.from_env()


def test_static_mode_needs_no_firewall(monkeypatch):
    static(monkeypatch)
    assert settings.firewall_id() is None
    settings.validate()


def test_create_app_refuses_to_start_on_a_bad_hetzner_setting(monkeypatch, ca):
    from backend.main import create_app

    hetzner(monkeypatch, ca)
    create_app()  # complete: starts
    monkeypatch.delenv("METIS_BURST_CA_FILE")
    with pytest.raises(settings.BurstConfigError, match="CA_FILE"):
        create_app()


# ---------------- TLS name default ----------------
def test_the_tls_name_defaults_to_the_worker_certificate_name_in_hetzner_mode(monkeypatch, ca):
    hetzner(monkeypatch, ca)
    assert settings.tls_name() == "metis-worker"
    c = runtime.client()  # the client that runs jobs, not only the launcher's health client
    assert c._tls_name == "metis-worker" and c._ca == ca


def test_an_explicit_tls_name_wins_and_static_has_no_default(monkeypatch, ca):
    hetzner(monkeypatch, ca, TLS_NAME="other-name")
    assert settings.tls_name() == "other-name"
    monkeypatch.delenv("METIS_BURST_TLS_NAME")
    monkeypatch.setenv("METIS_BURST_MODE", "static")
    monkeypatch.setenv("METIS_BURST_WORKER_URL", "http://127.0.0.1:9")
    assert settings.tls_name() is None and runtime.client()._tls_name is None


# ---------------- the worker's model must be the one this host publishes ----------------
@pytest.fixture
def worker(tmp_path):
    app = create_worker_app(SECRET, registry=FakeRegistry(), md_run=fake_md_run, work_root=tmp_path / "w")
    with LiveServer(app) as srv:
        yield srv


def remote(worker, local=None):
    launcher = FakeLauncher(worker.url)
    return RemoteModelRegistry(
        local or FakeRegistry(), BurstClient(SECRET, lambda: worker.url), launcher
    ), launcher


def test_a_matching_model_version_is_accepted(worker):
    reg, _ = remote(worker)
    assert str(reg.predict("logd_oadmet", "CCO", 20).prediction.model_version_id) == version_id("logd_oadmet")


def test_a_different_model_version_on_the_worker_is_refused_with_a_fixed_code(worker):
    local = FakeRegistry()
    local.model_card = lambda endpoint: type(
        "C", (), {"endpoint": endpoint, "version": "v2", "weights_sha256": "a" * 64}
    )()
    reg, _ = remote(worker, local)  # this host publishes v2, the snapshot has v1
    with pytest.raises(BurstError) as e:
        reg.predict("logd_oadmet", "CCO", 20)
    assert e.value.code == "model_mismatch" and version_id("logd_oadmet") not in str(e.value)


def test_an_answer_for_another_endpoint_or_ensemble_is_refused(worker, monkeypatch):
    from burst_support import detail

    reg, _ = remote(worker)
    for wrong in (detail("ksol_oadmet", 20), detail("logd_oadmet", 10)):
        monkeypatch.setattr(reg._client, "predict", lambda *a, _w=wrong, **k: _w.model_dump(mode="json"))
        with pytest.raises(BurstError) as e:
            reg.predict("logd_oadmet", "CCO", 20)
        assert e.value.code == "model_mismatch"


def test_an_endpoint_this_host_does_not_publish_never_wakes_the_worker(worker):
    from admet.registry.registry import NotTrained

    local = FakeRegistry()

    def no_card(endpoint):
        raise NotTrained(endpoint)

    local.model_card = no_card
    reg, launcher = remote(worker, local)
    with pytest.raises(NotTrained):
        reg.predict("logd_oadmet", "CCO", 20)
    assert launcher.starts == 0  # the lease was never taken


# ---------------- the unit file and the tools file match the layout ----------------
UNIT = (ROOT / "deploy/burst/metis-worker.service").read_text()


def test_the_unit_waits_for_cloud_init_and_uses_the_canonical_layout():
    assert "ConditionPathExists=/etc/metis-burst.env" in UNIT
    assert re.search(
        r"^EnvironmentFile=/etc/metis-burst\.env$", UNIT, re.M
    )  # no `-`: never starts without it
    assert re.search(r"^After=network-online\.target$", UNIT, re.M)
    assert (
        "ExecStart=/opt/metis/venv/bin/python -m backend.burst.worker_main" in UNIT and "--port 8443" in UNIT
    )
    assert "Environment=AMBERHOME=/opt/metis/mdenv" in UNIT
    assert "Environment=METIS_FPOCKET=/opt/metis/mdenv/bin/fpocket" in UNIT
    path = re.search(r"^Environment=PATH=(.+)$", UNIT, re.M).group(1)
    assert path.split(":") == [
        "/opt/metis/venv/bin",
        "/opt/metis/mdenv/bin",
        "/usr/bin",
        "/bin",
    ]  # the venv first, so its python wins over the conda python; the real conda bin, never symlinks to it
    assert not [ln for ln in UNIT.splitlines() if "tools-bin" in ln and not ln.startswith("#")]
    assert "Restart=on-failure" in UNIT and "RestartSec=5" in UNIT and "StartLimitIntervalSec=0" in UNIT
    assert (
        "METIS_BURST_MODE=off" in UNIT
        and "HCLOUD" not in UNIT
        and "SECRET" not in UNIT.split("[Service]")[1].replace("EnvironmentFile", "")
    )


def test_the_unit_is_never_ordered_after_cloud_init_so_runcmd_cannot_deadlock_on_it():
    """cloud-init's runcmd runs inside cloud-final.service, which stays activating until runcmd returns. `systemctl start`
    blocks on the unit's job; a job ordered After=cloud-final would wait for cloud-final: a deadlock (the boot never
    finishes). So: no ordering on any cloud-init unit (the runcmd line itself is checked in test_hetzner.py)."""
    ordering = [ln for ln in UNIT.splitlines() if re.match(r"(After|Requires|Wants|BindsTo|PartOf)=", ln)]
    assert ordering and not [ln for ln in ordering if "cloud" in ln]
    assert "WantedBy=multi-user.target" in UNIT


def test_the_worker_tools_file_matches_the_api_image_versions_without_gromacs():
    worker = (ROOT / "deploy/burst/tools-environment.yml").read_text()
    shared = (ROOT / "deploy/tools-environment.yml").read_text()
    deps = lambda t: re.findall(r"^\s*-\s+([a-z0-9._-]+)=([0-9.]+)", t, re.M)  # noqa: E731
    assert dict(deps(worker)) == {k: v for k, v in deps(shared) if k != "gromacs"} and "gromacs" in dict(
        deps(shared)
    )
    assert "gromacs" not in dict(deps(worker))
    assert (
        dict(deps(worker))["python"] == "3.12" and dict(deps(shared))["python"] == "3.12"
    )  # never the solver's pick


def test_the_explicit_lock_is_the_tested_environment():
    lock = (ROOT / "deploy/burst/tools-environment.lock").read_text()
    assert "@EXPLICIT" in lock and "platform: linux-64" in lock
    urls = [ln for ln in lock.splitlines() if ln.startswith("https://")]
    assert len(urls) > 100 and all(
        re.fullmatch(r"https://conda\.anaconda\.org/conda-forge/\S+#[0-9a-f]{32}", u) for u in urls
    )
    names = {u.rsplit("/", 1)[1].rsplit("-", 2)[0] for u in urls}
    assert {"python", "ambertools", "fpocket", "gemmi", "parmed"} <= names
    assert not {n for n in names if n.startswith("gromacs")}
    assert (
        re.search(r"/python-3\.12\.\d+-", lock) and "/ambertools-26.0-" in lock and "/fpocket-4.2.3-" in lock
    )


def test_the_pip_constraints_are_exact_and_agree_with_the_requirements_files():
    cons = {}
    for ln in (ROOT / "deploy/burst/pip-constraints.txt").read_text().splitlines():
        if ln and not ln.startswith("#"):
            name, ver = ln.split("==")
            cons[name.lower().replace("_", "-")] = ver
    assert len(cons) > 80
    for rel in (
        "requirements.txt",
        "requirements-md.txt",
        "deploy/requirements-admet-cpu.txt",
        "admet/requirements.txt",
    ):
        for ln in (ROOT / rel).read_text().splitlines():
            m = re.match(r"^([A-Za-z0-9_.\-]+)==([\w.]+)\s*(#.*)?$", ln.strip())
            if m and not m.group(1).startswith("pytest"):
                name = m.group(1).lower().replace("_", "-")
                assert name in cons and cons[name].split("+")[0] == m.group(2), (rel, ln)
    assert cons["torch"] == "2.15.0+cpu"


# ---------------- the certificate file holds a public certificate and nothing else ----------------
KEY_BODY = "TUVUSVMtVEVTVC1LRVktQk9EWS1ORVZFUi1FQ0hPRUQ="


@pytest.mark.parametrize(
    "label",
    ["PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "ENCRYPTED PRIVATE KEY", "OPENSSH PRIVATE KEY"],
)
def test_a_private_key_in_the_certificate_file_refuses_to_start(monkeypatch, tmp_path, label):
    f = tmp_path / "worker-cert.pem"
    key = f"-----BEGIN {label}-----\n{KEY_BODY}\n-----END {label}-----\n"
    for text in (key, CERT_PEM + key, key + CERT_PEM):  # alone, certificate then key, key then certificate
        f.write_text(text)
        static(monkeypatch, CA_FILE=str(f))
        with pytest.raises(settings.BurstConfigError, match="private key") as e:
            settings.validate()
        assert KEY_BODY not in str(e.value)  # nothing from the file is echoed


@pytest.mark.parametrize(
    ("text", "data"),
    [
        ("", None),
        ("not a certificate\n", None),
        ("-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n", None),
        (CERT_PEM + "-----BEGIN X509 CRL-----\nAAAA\n-----END X509 CRL-----\n", None),
        (None, b"\xff\xfe-----BEGIN CERTIFICATE-----"),
        (CERT_PEM + "# " + "x" * 70000, None),
    ],
)
def test_anything_but_certificate_blocks_is_refused(monkeypatch, tmp_path, text, data):
    f = tmp_path / "worker-cert.pem"
    f.write_bytes(data if data is not None else text.encode())
    static(monkeypatch, CA_FILE=str(f))
    with pytest.raises(settings.BurstConfigError, match="CA_FILE"):
        settings.validate()


def test_one_or_more_certificate_blocks_are_accepted(monkeypatch, tmp_path):
    f = tmp_path / "worker-cert.pem"
    f.write_text("# worker certificate\n" + CERT_PEM + CERT_PEM)
    static(monkeypatch, CA_FILE=str(f))
    settings.validate()
    assert settings.ca_file() == str(f)


def test_hetzner_mode_also_refuses_a_key_in_the_certificate_file(monkeypatch, ca, tmp_path):
    Path(ca).write_text(CERT_PEM + f"-----BEGIN PRIVATE KEY-----\n{KEY_BODY}\n-----END PRIVATE KEY-----\n")
    hetzner(monkeypatch, ca)
    with pytest.raises(settings.BurstConfigError, match="private key"):
        settings.validate()


def test_worker_main_pins_fetching_off(monkeypatch):
    import os

    from backend.burst import worker_main

    monkeypatch.setenv("METIS_DOCKPREP_FETCH", "1")
    monkeypatch.delenv("METIS_BURST_SECRET", raising=False)
    worker_main.main(["--port", "1"])  # refuses to start without a secret, after the switches are pinned
    assert os.environ["METIS_DOCKPREP_FETCH"] == "0" and os.environ["METIS_QSAR_FETCH"] == "0"
