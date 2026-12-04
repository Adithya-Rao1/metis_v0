"""The trust boundary for `model.joblib` (a pickle: loading it runs code).

Rules, all enforced here and again inside qsarkit before the bytes are unpickled:
  * user uploads are never deserialised: they are CSV text, parsed as text;
  * a model is loaded only from `<root>/<owner>/<job>/model.joblib`, a regular file that this service's own worker
    wrote, inside the job folder of the authenticated owner (the owner folder comes from the session, the job id is
    32 hex characters, no part of the path is user text);
  * no symlink anywhere on that path, the file is owned by this process's user and not group/world-writable;
  * its SHA-256 equals the digest the worker recorded in meta.json right after writing it (checked on the same bytes
    that are then unpickled, so a swap between check and use does nothing);
  * loading happens only in a sandboxed child (rlimits, scrubbed environment, wall-clock timeout), never in the API."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from . import store
from .errors import QsarError

_SHA = re.compile(r"^[0-9a-f]{64}$")


def model_digest(meta: dict) -> str:
    sha = meta.get("model_sha256")
    if not isinstance(sha, str) or not _SHA.match(sha):
        raise QsarError("not_ready", "The model is not available.", 409)
    return sha


def check_model_file(owner: str, jid: str, meta: dict) -> tuple[Path, str]:
    """(job folder, digest) for a job whose model may be loaded, else QsarError. Cheap pre-check in the API process:
    nothing is read or unpickled here."""
    d = store.job_dir(owner, jid)
    if d is None:
        raise QsarError("not_found", "Job not found.", 404)
    sha = model_digest(meta)
    f = d / "run" / "model.joblib"
    try:
        for p in (store.root(), store.root() / owner.replace("-", ""), d, d / "run", f):
            if p.is_symlink():
                raise QsarError("not_ready", "The model is not available.", 409)
        st = os.lstat(f)
    except OSError:
        raise QsarError("not_ready", "The model is not available.", 409) from None
    if (
        not stat.S_ISREG(st.st_mode)
        or (hasattr(os, "getuid") and st.st_uid != os.getuid())
        or st.st_mode & 0o022
    ):
        raise QsarError("not_ready", "The model is not available.", 409)
    return d / "run", sha
