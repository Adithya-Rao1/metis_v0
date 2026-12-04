"""Request signing between the API host and the worker. A signature covers method, path, timestamp, nonce, the sha256 of
the body and the job id, with a shared secret. The worker refuses stale timestamps and any nonce it has seen."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
import uuid

SKEW_S = 60
H_TS, H_NONCE, H_SHA, H_SIG = "X-Metis-Ts", "X-Metis-Nonce", "X-Metis-Body-Sha256", "X-Metis-Sig"


def body_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mac(secret: bytes, method: str, path: str, ts: str, nonce: str, sha: str) -> str:
    msg = "\n".join(("metis-burst-v1", method.upper(), path, ts, nonce, sha)).encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def sign(secret: bytes, method: str, path: str, sha: str, now: float | None = None) -> dict[str, str]:
    ts, nonce = str(int(now if now is not None else time.time())), uuid.uuid4().hex
    return {H_TS: ts, H_NONCE: nonce, H_SHA: sha, H_SIG: _mac(secret, method, path, ts, nonce, sha)}


class NonceCache:
    """Remembers nonces for twice the allowed skew so a captured request cannot be replayed."""

    def __init__(self) -> None:
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def add(self, nonce: str, now: float) -> bool:
        """True when new (and now remembered); False when it was already used."""
        with self._lock:
            for k in [k for k, t in self._seen.items() if now - t > 2 * SKEW_S]:
                del self._seen[k]
            if nonce in self._seen:
                return False
            self._seen[nonce] = now
            return True


def verify(
    secret: bytes, method: str, path: str, headers, nonces: NonceCache, now: float | None = None
) -> str | None:
    """Returns None when the request is authentic and fresh, else a fixed reason code. `headers` is any mapping."""
    now = now if now is not None else time.time()
    ts, nonce, sha, sig = (headers.get(h) for h in (H_TS, H_NONCE, H_SHA, H_SIG))
    if not (ts and nonce and sha and sig) or len(nonce) > 64 or len(sha) != 64:
        return "unsigned"
    try:
        if abs(now - int(ts)) > SKEW_S:
            return "stale"
    except ValueError:
        return "unsigned"
    if not hmac.compare_digest(sig, _mac(secret, method, path, ts, nonce, sha)):
        return "bad_signature"
    if not nonces.add(nonce, now):
        return "replayed"
    return None
