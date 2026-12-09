"""The Hetzner launcher against a fake API: boot, wait, delete, budgets, orphans, and what is sent at boot."""

import json
import shutil
import subprocess

import pytest
from burst_support import CERT_PEM, SECRET, FakeRegistry, fake_md_run, write_manifest

from backend.burst import settings
from backend.burst.client import BurstClient
from backend.burst.hetzner import BootCounter, HetznerApi, HetznerLauncher
from backend.burst.launcher import BurstError
from backend.burst.worker_service import create_worker_app

OPENSSL = shutil.which("openssl") or "openssl"


class FakeHetzner:
    def __init__(self, ready_after=1):
        self.servers, self.next_id, self.ready_after, self.polls, self.created = {}, 1, ready_after, {}, []
        self.deleted = []

    def request(self, method, path, body=None):
        if method == "POST" and path == "/servers":
            sid = self.next_id
            self.next_id += 1
            s = {
                "id": sid,
                "created": "2026-12-04T10:00:00+00:00",
                "status": "starting",
                "public_net": {},
                "body": body,
            }
            self.servers[sid] = s
            self.created.append(body)
            return {"server": s}
        if method == "GET" and path.startswith("/servers/"):
            sid = int(path.rsplit("/", 1)[1])
            self.polls[sid] = self.polls.get(sid, 0) + 1
            s = self.servers[sid]
            if self.polls[sid] >= self.ready_after:
                s.update(status="running", public_net={"ipv4": {"ip": "203.0.113.7"}})
            return {"server": s}
        if method == "GET" and path.startswith("/servers?"):
            return {"servers": list(self.servers.values())}
        if method == "DELETE":
            sid = int(path.rsplit("/", 1)[1])
            self.servers.pop(sid, None)
            self.deleted.append(sid)
            return {}
        raise AssertionError((method, path))


class Healthy:
    def __init__(self, ok=True):
        self.ok = ok

    def health(self, timeout=5):
        return self.ok


def make(tmp_path, fake=None, healthy=True, t=None, **kw):
    fake = fake or FakeHetzner()
    t = t or [1_000_000.0]
    lz = HetznerLauncher(
        HetznerApi("tok", request=fake.request),
        Healthy(healthy),
        SECRET,
        "123",
        counter=BootCounter(tmp_path / "boots.json", lambda: t[0]),
        clock=lambda: t[0],
        sleep=lambda s: t.__setitem__(0, t[0] + s),
        **kw,
    )
    return lz, fake, t


def test_a_job_boots_the_worker_and_the_secret_is_the_only_thing_sent(tmp_path):
    lz, fake, _ = make(tmp_path, firewall_id=77)
    with lz.lease():
        assert lz.url() == "https://203.0.113.7:8443"
    body = fake.created[0]
    assert (
        body["image"] == "123"
        and body["labels"] == {"metis-burst": "1"}
        and body["firewalls"] == [{"firewall": 77}]
    )
    assert body["public_net"]["enable_ipv6"] is False
    ud = body["user_data"]
    assert f"METIS_BURST_SECRET={SECRET.decode()}" in ud and "0600" in ud
    assert (
        "systemctl enable --now --no-block metis-worker" in ud and "restart" not in ud
    )  # the unit is not enabled in the snapshot
    assert "token" not in ud.lower() and "tok" not in json.dumps(
        {k: v for k, v in body.items() if k != "user_data"}
    )


def test_idle_worker_is_deleted_and_the_next_job_boots_a_new_one(tmp_path):
    lz, fake, t = make(tmp_path)
    with lz.lease():
        pass
    assert lz.maybe_stop(idle_s=600) is False
    t[0] += 601
    assert lz.maybe_stop(idle_s=600) is True and fake.servers == {} and fake.deleted == [1]
    with pytest.raises(BurstError):
        lz.url()
    with lz.lease():
        pass
    assert len(fake.created) == 2


def test_a_worker_that_never_turns_healthy_is_deleted_and_reported(tmp_path):
    lz, fake, _ = make(tmp_path, healthy=False)
    with pytest.raises(BurstError) as e, lz.lease():
        pass
    assert e.value.code == "boot_timeout" and fake.servers == {} and not lz.running


def test_the_daily_boot_budget_stops_further_boots(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_BURST_MAX_BOOTS_PER_DAY", "2")
    lz, fake, t = make(tmp_path)
    for _ in range(2):
        with lz.lease():
            pass
        t[0] += 700
        lz.maybe_stop(idle_s=600)
    with pytest.raises(BurstError) as e, lz.lease():
        pass
    assert e.value.code == "budget" and len(fake.created) == 2
    t[0] += 86400  # the window rolls over
    with lz.lease():
        pass
    assert len(fake.created) == 3


def test_the_boot_count_survives_a_restart(tmp_path):
    lz, _, t = make(tmp_path)
    with lz.lease():
        pass
    again = BootCounter(tmp_path / "boots.json", lambda: t[0])
    assert len(again.recent()) == 1
    (tmp_path / "boots.json").write_text("garbage")
    assert again.recent() == []


def test_orphans_are_deleted_before_a_new_boot(tmp_path):
    fake = FakeHetzner()
    fake.request("POST", "/servers", {})  # a server this process knows nothing about
    lz, fake, _ = make(tmp_path, fake=fake)
    with lz.lease():
        pass
    assert fake.deleted == [1] and list(fake.servers) == [2]


def test_a_worker_past_the_uptime_cap_is_removed_even_while_busy(tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_BURST_MAX_UPTIME_S", "600")
    lz, fake, t = make(tmp_path)
    with lz.lease():
        t[0] += 601
        assert lz.maybe_stop() is True and fake.servers == {}


def test_api_errors_become_a_fixed_code_without_the_token(tmp_path):
    def boom(method, path, body=None):
        raise BurstError("unavailable", "hetzner api unreachable")

    lz = HetznerLauncher(
        HetznerApi("secret-token", request=boom),
        Healthy(),
        SECRET,
        "1",
        counter=BootCounter(tmp_path / "b.json"),
    )
    with pytest.raises(BurstError) as e, lz.lease():
        pass
    assert e.value.code == "unavailable" and "secret-token" not in str(e.value)


def test_from_env_requires_a_token_and_a_numeric_snapshot(monkeypatch, tmp_path):
    monkeypatch.setenv("METIS_BURST_SECRET", SECRET.decode())
    for k in ("METIS_BURST_HCLOUD_TOKEN", "METIS_BURST_SNAPSHOT_ID"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(settings.BurstConfigError):
        HetznerLauncher.from_env()
    monkeypatch.setenv("METIS_BURST_HCLOUD_TOKEN", "t")
    monkeypatch.setenv("METIS_BURST_SNAPSHOT_ID", "abc")
    with pytest.raises(settings.BurstConfigError):
        HetznerLauncher.from_env()
    monkeypatch.setenv("METIS_BURST_SNAPSHOT_ID", "42")
    monkeypatch.setenv("METIS_BURST_MODE", "hetzner")
    monkeypatch.setenv("METIS_BURST_FIREWALL_ID", "7")
    ca = tmp_path / "worker-cert.pem"
    ca.write_text(CERT_PEM)
    monkeypatch.setenv("METIS_BURST_CA_FILE", str(ca))
    monkeypatch.setenv("METIS_BURST_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("METIS_REGISTRY_DIR", str(tmp_path))
    write_manifest(tmp_path)
    lz = HetznerLauncher.from_env()
    assert (
        lz.firewall_id == 7
        and lz.snapshot_id == "42"
        and lz.tls_name == "metis-worker"
        and lz.client._tls_name == "metis-worker"
    )


def test_the_launcher_built_from_the_environment_attaches_its_firewall_to_the_server(monkeypatch, tmp_path):
    """The path production uses (settings -> from_env -> create-server request), not a hand-built launcher."""
    ca = tmp_path / "worker-cert.pem"
    ca.write_text(CERT_PEM)
    for k, v in {
        "METIS_BURST_MODE": "hetzner",
        "METIS_BURST_SECRET": SECRET.decode(),
        "METIS_BURST_HCLOUD_TOKEN": "tok",
        "METIS_BURST_SNAPSHOT_ID": "123",
        "METIS_BURST_FIREWALL_ID": "7",
        "METIS_BURST_CA_FILE": str(ca),
        "METIS_BURST_STATE_DIR": str(tmp_path),
        "METIS_REGISTRY_DIR": str(tmp_path),
    }.items():
        monkeypatch.setenv(k, v)
    write_manifest(tmp_path)
    launcher = HetznerLauncher.from_env()
    fake = FakeHetzner()
    launcher.api.request = fake.request
    launcher.client = Healthy(True)
    with launcher.lease():
        pass
    body = fake.created[0]
    assert (
        body["firewalls"] == [{"firewall": 7}]
        and body["server_type"] == "cpx42"
        and body["location"] == "nbg1"
    )


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs the openssl binary")
def test_the_client_checks_the_certificate_against_a_fixed_name_not_the_address(tmp_path):
    """The worker has no DNS name: connect by IP, verify against METIS_BURST_TLS_NAME, reject any other certificate."""
    from burst_support import LiveServer

    def cert(name, d):
        d.mkdir()
        subprocess.run(  # noqa: S603 - fixed argv in a test
            [
                OPENSSL,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "2",
                "-subj",
                f"/CN={name}",
                "-addext",
                f"subjectAltName=DNS:{name}",
                "-keyout",
                str(d / "k.pem"),
                "-out",
                str(d / "c.pem"),
            ],
            check=True,
            capture_output=True,
        )
        return d / "c.pem", d / "k.pem"

    c1, k1 = cert("metis-worker", tmp_path / "a")
    app = create_worker_app(SECRET, registry=FakeRegistry(), md_run=fake_md_run, work_root=tmp_path / "w")
    srv = LiveServer(app, ssl=(str(k1), str(c1)))
    with srv:
        url = f"https://127.0.0.1:{srv.port}"
        assert BurstClient(SECRET, lambda: url, str(c1), tls_name="metis-worker").health() is True
        assert BurstClient(SECRET, lambda: url, str(c1), tls_name="other-name").health() is False
        c2, _ = cert("metis-worker", tmp_path / "b")  # same name, different certificate
        assert BurstClient(SECRET, lambda: url, str(c2), tls_name="metis-worker").health() is False
