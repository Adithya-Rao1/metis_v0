"""HTTP client for the worker, on the standard library (no new dependency). Every request is signed; every response
carries a signature that is checked against the body. Failures raise BurstError with a fixed code."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import ssl
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from . import signing
from .launcher import BurstError

MAX_JSON_RESPONSE = 4 * 1024 * 1024
_CHUNK = 1 << 20


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


class _NamedHTTPS(http.client.HTTPSConnection):
    """HTTPS to an IP address with the certificate checked against `tls_name` (the worker has no public DNS name)."""

    def __init__(self, host: str, port: int, tls_name: str, **kw) -> None:
        super().__init__(host, port, **kw)
        self._tls_name, self._ctx = tls_name, kw["context"]

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        self.sock = self._ctx.wrap_socket(self.sock, server_hostname=self._tls_name)


class BurstClient:
    def __init__(
        self, secret: bytes, url: Callable[[], str], ca_file: str | None = None, tls_name: str | None = None
    ) -> None:
        self._secret, self._url, self._ca, self._tls_name = secret, url, ca_file, tls_name
        self._nonces = signing.NonceCache()

    def _conn(self, timeout: float) -> http.client.HTTPConnection:
        u = urlsplit(self._url())
        host = u.hostname or ""
        if not host:
            raise BurstError("config", "no worker address")
        if u.scheme == "https":
            ctx = ssl.create_default_context(cafile=self._ca)  # verifies the certificate and the host name
            if self._tls_name:  # connect by address, verify the certificate against a fixed name
                return _NamedHTTPS(host, u.port or 443, self._tls_name, timeout=timeout, context=ctx)
            return http.client.HTTPSConnection(host, u.port or 443, timeout=timeout, context=ctx)
        return http.client.HTTPConnection(host, u.port or 80, timeout=timeout)

    def _call(
        self,
        method: str,
        path: str,
        sha: str,
        body: bytes | Path | None,
        timeout: float,
        extra: dict[str, str] | None = None,
        sink: Path | None = None,
        max_bytes: int = MAX_JSON_RESPONSE,
        signed: bool = True,
    ) -> tuple[int, dict, bytes | None]:
        headers = {**(signing.sign(self._secret, method, path, sha) if signed else {}), **(extra or {})}
        conn = self._conn(timeout)
        try:
            if isinstance(body, Path):
                headers["Content-Length"] = str(body.stat().st_size)
                with open(body, "rb") as f:
                    conn.request(method, path, body=f, headers=headers)
            else:
                conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            status, rh = resp.status, {k.lower(): v for k, v in resp.getheaders()}
            data = None
            if sink is not None and status == 200:
                h, n = hashlib.sha256(), 0
                with open(sink, "wb") as f:
                    while chunk := resp.read(_CHUNK):
                        n += len(chunk)
                        if n > max_bytes:
                            raise BurstError("bad_response", "response too large")
                        h.update(chunk)
                        f.write(chunk)
                digest = h.hexdigest()
            else:
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise BurstError("bad_response", "response too large")
                digest = signing.body_sha256(data)
            if status == 200 and signed:
                reason = signing.verify(
                    self._secret, "RESPONSE", path, {k: rh.get(k.lower()) for k in _SIG_HEADERS}, self._nonces
                )
                if reason is not None or rh.get(signing.H_SHA.lower()) != digest:
                    raise BurstError("bad_response", "unsigned or altered response")
            return status, rh, data
        except BurstError:
            raise
        except TimeoutError:
            raise BurstError("timeout") from None
        except (OSError, http.client.HTTPException, ssl.SSLError):
            raise BurstError("unavailable") from None
        finally:
            conn.close()

    @staticmethod
    def _error(status: int, data: bytes | None) -> BurstError:
        code = "refused"
        try:
            d = json.loads(data or b"{}").get("detail")
            if isinstance(d, dict) and isinstance(d.get("code"), str):
                code = d["code"][:40]
        except (ValueError, AttributeError):
            pass
        if status in (429, 503):
            return BurstError("busy")
        return BurstError(code if status in (404, 413, 422, 409) else "refused", f"worker answered {status}")

    # ---- calls
    def health(self, timeout: float = 5.0) -> bool:
        try:
            status, _, data = self._call("GET", "/health", "", None, timeout, signed=False)
            return status == 200 and json.loads(data or b"{}").get("ok") is True
        except (BurstError, ValueError):
            return False

    def predict(self, endpoint: str, smiles: str, ensemble_n: int, timeout: float = 300.0) -> dict:
        body = json.dumps({"endpoint": endpoint, "smiles": smiles, "ensemble_n": ensemble_n}).encode()
        status, _, data = self._call("POST", "/v1/predict", signing.body_sha256(body), body, timeout)
        if status != 200:
            raise self._error(status, data)
        try:
            return json.loads(data or b"")
        except ValueError:
            raise BurstError("bad_response") from None

    def run_job(
        self, kind: str, op: str, job_id: str, archive: Path, result: Path, timeout: float, max_bytes: int
    ) -> None:
        """Send the job folder (as the tar `archive`), run `op` on the worker, write the changed files to `result`.
        `kind` is the worker route: mdprep or qsar."""
        status, _, data = self._call(
            "POST",
            f"/v1/{kind}/{op}",
            _sha_file(archive),
            archive,
            timeout,
            extra={"X-Metis-Job": job_id},
            sink=result,
            max_bytes=max_bytes,
        )
        if status != 200:
            raise self._error(status, data)

    def run_mdprep(
        self, op: str, job_id: str, archive: Path, result: Path, timeout: float, max_bytes: int
    ) -> None:
        self.run_job("mdprep", op, job_id, archive, result, timeout, max_bytes)

    def dockprep(self, op: str, payload: bytes, timeout: float, max_bytes: int = 90 * 1024 * 1024) -> dict:
        """Run one docking-prep op on the worker. Returns {"ok": ...} or {"error": {code, message, status}} exactly as the
        local sandbox produces it."""
        status, _, data = self._call(
            "POST", f"/v1/dockprep/{op}", signing.body_sha256(payload), payload, timeout, max_bytes=max_bytes
        )
        if status != 200:
            raise self._error(status, data)
        try:
            msg = json.loads(data or b"")
        except ValueError:
            raise BurstError("bad_response") from None
        if not isinstance(msg, dict) or not ("ok" in msg or "error" in msg):
            raise BurstError("bad_response")
        return msg

    def purge(self, job_id: str, timeout: float = 15.0) -> None:
        """Ask the worker to delete its copy of a job (best effort, idempotent)."""
        with contextlib.suppress(BurstError):
            self._call("DELETE", f"/v1/mdprep/{job_id}", signing.body_sha256(b""), None, timeout)


_SIG_HEADERS = (signing.H_TS, signing.H_NONCE, signing.H_SHA, signing.H_SIG)
