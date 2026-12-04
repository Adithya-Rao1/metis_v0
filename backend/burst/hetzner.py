"""Create the worker VM on Hetzner Cloud when a heavy job arrives and delete it when idle.

The server is made from a snapshot (scripts/burst/build_worker_snapshot.md describes how it is built) that already holds
the worker code, its Python environment, the three model bundles and a TLS certificate whose name is METIS_BURST_TLS_NAME.
Only the shared secret is sent at boot (cloud-init user data). Every server carries the label `metis-burst=1`, so the
orphan reaper can find and delete servers this process lost track of, or that outlived the uptime cap.

Environment: METIS_BURST_HCLOUD_TOKEN, METIS_BURST_SNAPSHOT_ID (required); METIS_BURST_SERVER_TYPE (default cpx41),
METIS_BURST_LOCATION (default nbg1), METIS_BURST_FIREWALL_ID (optional but recommended: allow the worker port only from
the API host), METIS_BURST_PORT (8443), METIS_BURST_STATE_DIR (boot counter; default the system temp dir)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from . import settings
from .client import BurstClient
from .launcher import BurstError, Launcher

API = "https://api.hetzner.cloud/v1"
LABEL = "metis-burst"


class HetznerApi:
    """The few Hetzner Cloud calls we need. `request` is replaceable in tests."""

    def __init__(self, token: str, request: Callable[..., dict] | None = None) -> None:
        self._token = token
        self.request = request or self._request

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(  # noqa: S310 - fixed https API host
            API + path,
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310  # nosec B310
                raw = r.read()
        except urllib.error.HTTPError as exc:
            raise BurstError("unavailable", f"hetzner {method} {path.split('?')[0]} -> {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise BurstError("unavailable", "hetzner api unreachable") from None
        return json.loads(raw) if raw else {}

    def create_server(
        self, name: str, server_type: str, image: str, location: str, user_data: str, fw: int | None
    ):
        body: dict = {
            "name": name,
            "server_type": server_type,
            "image": image,
            "location": location,
            "user_data": user_data,
            "labels": {LABEL: "1"},
            "start_after_create": True,
            "public_net": {"enable_ipv4": True, "enable_ipv6": False},
        }
        if fw:
            body["firewalls"] = [{"firewall": fw}]
        return self.request("POST", "/servers", body)["server"]

    def get_server(self, sid: int) -> dict:
        return self.request("GET", f"/servers/{sid}")["server"]

    def delete_server(self, sid: int) -> None:
        self.request("DELETE", f"/servers/{sid}")

    def list_workers(self) -> list[dict]:
        return self.request("GET", f"/servers?label_selector={LABEL}%3D1&per_page=50").get("servers", [])


class BootCounter:
    """Boots in the last 24 h, kept in a small file so a restart of the API does not reset the daily budget."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path, self._clock = path, clock

    def _read(self) -> list[float]:
        try:
            return [float(t) for t in json.loads(self.path.read_text())]
        except (OSError, ValueError, TypeError):
            return []

    def recent(self) -> list[float]:
        now = self._clock()
        return [t for t in self._read() if now - t < 86400]

    def add(self) -> None:
        ts = [*self.recent(), self._clock()]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(ts))
        os.replace(tmp, self.path)


def _created_epoch(server: dict) -> float:
    try:
        return datetime.fromisoformat(server["created"]).astimezone(UTC).timestamp()
    except (KeyError, ValueError):
        return 0.0


class HetznerLauncher(Launcher):
    def __init__(
        self,
        api: HetznerApi,
        client: BurstClient,
        secret: bytes,
        snapshot_id: str,
        *,
        server_type: str = "cpx41",
        location: str = "nbg1",
        firewall_id: int | None = None,
        port: int = 8443,
        tls_name: str = "metis-worker",
        counter: BootCounter | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(clock)
        self.api, self.client, self._secret, self.snapshot_id = api, client, secret, snapshot_id
        self.server_type, self.location, self.firewall_id, self.port = (
            server_type,
            location,
            firewall_id,
            port,
        )
        self.tls_name, self._sleep = tls_name, sleep
        self.counter = counter or BootCounter(Path(tempfile.gettempdir()) / "metis_burst_boots.json", clock)
        self._server: dict | None = None
        self._ip: str | None = None
        self._booted_at = 0.0

    @classmethod
    def from_env(cls) -> HetznerLauncher:
        token = os.environ.get("METIS_BURST_HCLOUD_TOKEN", "")
        snapshot = os.environ.get("METIS_BURST_SNAPSHOT_ID", "")
        if not token or not snapshot.isdigit():
            raise settings.BurstConfigError(
                "METIS_BURST_HCLOUD_TOKEN and a numeric METIS_BURST_SNAPSHOT_ID are required"
            )
        fw = os.environ.get("METIS_BURST_FIREWALL_ID", "")
        tls = os.environ.get("METIS_BURST_TLS_NAME", "metis-worker")
        state = Path(os.environ.get("METIS_BURST_STATE_DIR") or tempfile.gettempdir())
        launcher: HetznerLauncher | None = None
        client = BurstClient(
            settings.secret(),
            lambda: launcher.url() if launcher else "",
            os.environ.get("METIS_BURST_CA_FILE") or None,
            tls_name=tls,
        )
        launcher = cls(
            HetznerApi(token),
            client,
            settings.secret(),
            snapshot,
            server_type=os.environ.get("METIS_BURST_SERVER_TYPE", "cpx41"),
            location=os.environ.get("METIS_BURST_LOCATION", "nbg1"),
            firewall_id=int(fw) if fw.isdigit() else None,
            port=int(os.environ.get("METIS_BURST_PORT", "8443")),
            tls_name=tls,
            counter=BootCounter(state / "metis_burst_boots.json"),
        )
        return launcher

    def url(self) -> str:
        if not self._ip:
            raise BurstError("unavailable", "no worker running")
        return f"https://{self._ip}:{self.port}"

    def _user_data(self) -> str:
        # the secret is the only thing sent at boot; the file is root-only and the worker unit reads it
        return (
            "#cloud-config\nwrite_files:\n"
            "  - path: /etc/metis-burst.env\n    permissions: '0600'\n    owner: root:root\n"
            f"    content: |\n      METIS_BURST_SECRET={self._secret.decode()}\n"
            f"runcmd:\n  - systemctl restart metis-worker\n"
        )

    def reap_orphans(self) -> int:
        """Delete labelled servers that are not ours or that outlived the uptime cap. Returns how many."""
        n, now = 0, self._clock()
        ours = self._server["id"] if self._server else None
        for s in self.api.list_workers():
            if s["id"] != ours or now - _created_epoch(s) > settings.max_uptime_s():
                self.api.delete_server(s["id"])
                n += 1
        return n

    def _start(self) -> None:
        if len(self.counter.recent()) >= settings.max_boots_per_day():
            raise BurstError("budget", "daily boot limit reached")
        self.reap_orphans()
        self.counter.add()
        name = f"metis-burst-{int(self._clock())}"
        srv = self.api.create_server(
            name, self.server_type, self.snapshot_id, self.location, self._user_data(), self.firewall_id
        )
        self._server, self._booted_at = srv, self._clock()
        try:
            self._wait_ready(srv["id"])
        except BurstError:
            self._delete_server()
            raise

    def _wait_ready(self, sid: int) -> None:
        deadline = self._clock() + settings.boot_s()
        while self._clock() < deadline:
            srv = self.api.get_server(sid)
            ip = (srv.get("public_net") or {}).get("ipv4", {}).get("ip")
            if srv.get("status") == "running" and ip:
                self._ip = ip
                if self.client.health(timeout=5):
                    return
            self._sleep(5)
        raise BurstError("boot_timeout", "worker did not become healthy in time")

    def _delete_server(self) -> None:
        srv, self._server, self._ip = self._server, None, None
        if srv:
            self.api.delete_server(srv["id"])

    def _stop(self) -> None:
        self._delete_server()

    def maybe_stop(self, now: float | None = None, idle_s: int | None = None) -> bool:
        """Besides the idle stop: a worker past the uptime cap is removed even when busy (cost guard)."""
        now = now if now is not None else self._clock()
        with self._lock:
            if self.running and now - self._booted_at > settings.max_uptime_s():
                self._stop()
                self.running = False
                return True
        return super().maybe_stop(now, idle_s)
