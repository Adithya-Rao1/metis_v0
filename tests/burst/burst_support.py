"""Shared helpers for the burst tests: a fake registry, a fake MD runner, a signed-request builder and a live server."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import uvicorn

from backend.burst import signing
from backend.schemas.interfaces import PredictionDetail

CERT_PEM = "-----BEGIN CERTIFICATE-----\nTUVUSVMtVEVTVC1DRVJUSUZJQ0FURS1CT0RZ\n-----END CERTIFICATE-----\n"  # shape only: the settings check reads labels
SECRET = b"s" * 40
JOB = "0123456789abcdef0123456789abcdef"


VERSION = "v1"
WEIGHTS = "w" * 64


def write_manifest(folder) -> None:
    """A manifest.json that lists one model: all the API host's startup check looks at (cards are read elsewhere)."""
    import json

    (folder / "manifest.json").write_text(json.dumps({"models": {"logd_oadmet": {}}}))


def version_id(endpoint: str) -> str:
    from admet.registry.registry import model_version_id

    return str(model_version_id(endpoint, VERSION, WEIGHTS))


def detail(endpoint="logd_oadmet", n=20, value=1.25, version=None) -> PredictionDetail:
    return PredictionDetail.model_validate(
        {
            "prediction": {
                "endpoint": endpoint,
                "kind": "regression",
                "model_version_id": version or version_id(endpoint),
                "ensemble_n": n,
                "value": value,
                "interval_low": value - 1,
                "interval_high": value + 1,
                "coverage": 0.9,
                "sample_size": 100,
                "method_note": "test",
                "breakdown": {
                    "ensemble_disagreement": 0.3,
                    "similarity_to_training": 0.3,
                    "assay_noise": 0.4,
                },
            },
            "runtime_seconds": 0.5,
        }
    )


class FakeRegistry:
    def __init__(self):
        self.calls = []

    def predict(self, endpoint, smiles, n):
        self.calls.append((endpoint, smiles, n))
        if endpoint == "missing_oadmet":
            from admet.registry.registry import NotTrained

            raise NotTrained(endpoint)
        if smiles == "boom":
            raise RuntimeError("secret structure text must never be echoed")
        return detail(endpoint, n)

    # the local (API host) side of RemoteModelRegistry
    def list_models(self):
        return []

    def model_card(self, endpoint):
        from types import SimpleNamespace

        return SimpleNamespace(endpoint=endpoint, version=VERSION, weights_sha256=WEIGHTS)

    def time_estimate_seconds(self, endpoint, n, count):
        return 1.0


def fake_md_run(op: str, folder: Path) -> None:
    """Stands in for backend.mdprep.runner._run: writes a result file and marks the job done in meta.json."""
    (folder / "run").mkdir(exist_ok=True)
    (folder / "run" / "system.top").write_text(f"top for {op}")
    meta = json.loads((folder / "meta.json").read_text())
    meta.update(state="done", result={"entries": [op]})
    (folder / "meta.json").write_text(json.dumps(meta))


def signed(
    method: str, path: str, body: bytes = b"", extra: dict | None = None, secret: bytes = SECRET
) -> dict:
    return {**signing.sign(secret, method, path, signing.body_sha256(body)), **(extra or {})}


WORK_ROOT_TIMEOUT_S = 5.0
WORK_ROOT_POLL_S = 0.02


def wait_until_empty(
    folder, timeout: float = WORK_ROOT_TIMEOUT_S, interval: float = WORK_ROOT_POLL_S
) -> None:
    """Assert that the worker's work root is empty, allowing for its cleanup to finish.

    The worker answers a job and then removes the job folder and its result file in a background task that runs after the
    response is sent, so a client that checks the folder the moment it has the answer can see the files the worker is about
    to remove. The check is the same (the folder must end up completely empty); it is polled every `interval` seconds for at
    most `timeout`, and the failure names what was left and for how long it was left."""
    start = time.monotonic()
    while True:
        try:
            left = sorted(p.name for p in Path(folder).iterdir())
        except FileNotFoundError:
            left = []
        waited = time.monotonic() - start
        if not left:
            return
        if waited >= timeout:
            raise AssertionError(
                f"the worker's work root {folder} still holds {left} {waited:.2f}s after the response "
                f"(its cleanup did not finish within {timeout}s)"
            )
        time.sleep(interval)


class LiveServer:
    """A uvicorn server on 127.0.0.1 in a thread. The port is chosen by binding a socket, and that socket STAYS bound and is handed to
    uvicorn: closing it and letting uvicorn bind the number again leaves a gap in which another process (a concurrent pytest run, an
    outgoing connection) can take the port. The socket is closed on exit and when the server fails to start."""

    def __init__(self, app, ssl=None):
        self.sock = socket.socket()
        try:
            self.sock.bind(("127.0.0.1", 0))
            self.sock.listen(
                socket.SOMAXCONN
            )  # listening from now on: on Linux a bound socket that is not listening can be shared
            self.port = self.sock.getsockname()[
                1
            ]  # by another socket that sets SO_REUSEADDR, which is what servers do
            self.server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=self.port,
                    log_level="warning",
                    lifespan="off",
                    ssl_keyfile=ssl[0] if ssl else None,
                    ssl_certfile=ssl[1] if ssl else None,
                )
            )
            self.thread = threading.Thread(
                target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True
            )
        except BaseException:
            self.sock.close()
            raise

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            if (
                not self.thread.is_alive()
            ):  # it failed while starting (a bad certificate, say): no point in waiting
                break
            time.sleep(0.05)
        self._stop()  # a failed __enter__ is never followed by __exit__
        raise RuntimeError("test server did not start")

    def _stop(self):
        self.server.should_exit = True
        if self.thread.ident is not None:
            self.thread.join(timeout=10)
        self.sock.close()

    def __exit__(self, *exc):
        self._stop()
