"""ChEMBL download for one target. OFF unless METIS_QSAR_FETCH=1 (the same style of switch as METIS_DOCKPREP_FETCH).

Runs inside the job (a pool thread, never in the request) and is bounded on every axis: only https://www.ebi.ac.uk
/chembl/api/data/ URLs, no redirects, allowlisted standard types, a record cap, a byte cap per page and in total, a
request cap, a per-request timeout and a wall-clock budget, and at most FETCH_RETRIES short retries of transient
failures (the toolkit's own 8 x 10 s retry loop is NOT used here: it could hold a worker for many minutes).
The network function is injected (`http_get`), so tests never touch the network.

ChEMBL data is CC BY-SA 3.0: `attribution()` builds the text that every result, report and figure from ChEMBL data
carries. Stdlib only (the API process must not import pandas)."""

from __future__ import annotations

import csv
import json
import os
import re
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import limits
from .errors import QsarError

HttpGet = Callable[[str, int, float], bytes]  # (url, max_bytes, timeout_s) -> body
BASE = f"https://{limits.FETCH_HOST}"
_TARGET = re.compile(limits.TARGET_RE)
COLUMNS = (
    "molecule_chembl_id",
    "canonical_smiles",
    "standard_type",
    "standard_relation",
    "standard_value",
    "standard_units",
    "assay_chembl_id",
)


class Transient(Exception):
    """A failure worth retrying (network error, timeout, 429, 5xx)."""


def fetch_enabled() -> bool:
    return os.environ.get("METIS_QSAR_FETCH") == "1"


def check_target(target: str) -> str:
    t = (target or "").strip().upper()
    if not _TARGET.match(t):
        raise QsarError("bad_target", "The ChEMBL target id must look like CHEMBL203.", 422)
    return t


def check_activity_type(activity_type: str) -> str:
    if activity_type not in limits.ACTIVITY_TYPES:
        raise QsarError("bad_request", "The activity type must be IC50, Ki, Kd or EC50.", 422)
    return activity_type


def check_url(url: str) -> str:
    """Only https, the ChEMBL host (exact match, no userinfo or port) and the data API path."""
    try:
        u = urllib.parse.urlsplit(url)
        ok = (
            u.scheme == "https"
            and u.hostname == limits.FETCH_HOST
            and u.username is None
            and u.port in (None, 443)
            and u.path.startswith(limits.FETCH_PATH_PREFIX)
            and ".." not in u.path
        )
    except ValueError:  # e.g. a non-numeric port
        ok = False
    if not ok:
        raise QsarError("bad_request", "That address is not allowed.", 400)
    return url


def urllib_http_get(url: str, max_bytes: int, timeout: float) -> bytes:  # pragma: no cover - real network
    """The real getter. https and the allowlisted host again (defence in depth), redirects refused."""
    import urllib.error
    import urllib.request

    check_url(url)

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003 - any redirect, on or off host, is refused
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "metis-qsar"})  # noqa: S310
        with opener.open(req, timeout=timeout) as r:  # noqa: S310 # nosec B310 - https and host checked above
            body = r.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        if e.code in (429, 500, 502, 503, 504):
            raise Transient from None
        raise QsarError("fetch_failed", "ChEMBL did not return the data.", 502) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Transient from None
    if len(body) > max_bytes:
        raise QsarError("too_large", "ChEMBL returned too much data.", 413)
    return body


@dataclass
class FetchInfo:
    rows: int
    truncated: bool
    release: str | None


class _Session:
    """Budget shared by every request of one download."""

    def __init__(self, http_get: HttpGet, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self.http_get, self.clock, self.sleep = http_get, clock, sleep
        self.deadline = clock() + limits.FETCH_TIMEOUT_S
        self.requests = 0
        self.bytes = 0

    def get_json(self, path_or_url: str) -> dict:
        url = path_or_url if path_or_url.startswith("https://") else BASE + path_or_url
        check_url(url)
        for attempt in range(limits.FETCH_RETRIES + 1):
            if self.requests >= limits.FETCH_MAX_REQUESTS or self.clock() >= self.deadline:
                raise QsarError(
                    "fetch_failed", "The ChEMBL download took too long or needed too many requests.", 504
                )
            self.requests += 1
            try:
                body = self.http_get(url, limits.FETCH_PAGE_BYTES, limits.FETCH_REQUEST_TIMEOUT_S)
                break
            except Transient:
                if attempt == limits.FETCH_RETRIES:
                    raise QsarError("fetch_failed", "ChEMBL could not be reached.", 502) from None
                self.sleep(
                    min(limits.FETCH_RETRY_PAUSE_S * (attempt + 1), max(0.0, self.deadline - self.clock()))
                )
        self.bytes += len(body)
        if len(body) > limits.FETCH_PAGE_BYTES or self.bytes > limits.FETCH_MAX_BYTES:
            raise QsarError("too_large", "ChEMBL returned too much data.", 413)
        try:
            page = json.loads(body)
        except ValueError:
            raise QsarError("fetch_failed", "ChEMBL returned an unreadable answer.", 502) from None
        if not isinstance(page, dict):
            raise QsarError("fetch_failed", "ChEMBL returned an unreadable answer.", 502)
        return page


def _release(session: _Session) -> str | None:
    """ChEMBL release name ("ChEMBL_34") when the status endpoint answers; None otherwise (never an error)."""
    try:
        v = session.get_json(f"{limits.FETCH_PATH_PREFIX}status.json").get("chembl_db_version")
    except QsarError:
        return None
    return v if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.\- ]{1,30}", v) else None


def fetch_activities(
    target: str,
    activity_type: str,
    dest: Path,
    http_get: HttpGet | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> FetchInfo:
    """Download binding-assay activity records for `target` into `dest` (CSV with the COLUMNS above)."""
    if not fetch_enabled():
        raise QsarError(
            "fetch_disabled", "Fetching from ChEMBL is not enabled on this server; upload a CSV.", 503
        )
    target, activity_type = check_target(target), check_activity_type(activity_type)
    session = _Session(http_get or urllib_http_get, clock, sleep)  # looked up at call time: tests replace it
    query = urllib.parse.urlencode(
        {
            "target_chembl_id": target,
            "standard_type": activity_type,
            "assay_type": "B",
            "limit": limits.FETCH_PAGE,
        }
    )
    url: str | None = f"{limits.FETCH_PATH_PREFIX}activity.json?{query}"
    rows: list[list[str]] = []
    truncated = False
    while url:
        page = session.get_json(url)
        acts = page.get("activities")
        meta = page.get("page_meta")
        if not isinstance(acts, list) or not isinstance(meta, dict):
            raise QsarError("fetch_failed", "ChEMBL returned an unexpected answer.", 502)
        for a in acts:
            if isinstance(a, dict) and a.get("standard_type") == activity_type:
                rows.append(
                    ["" if a.get(c) is None else str(a.get(c))[: limits.MAX_CELL_LEN] for c in COLUMNS]
                )
        nxt = meta.get("next")
        if len(rows) >= limits.FETCH_ROWS:
            truncated = bool(nxt) or len(rows) > limits.FETCH_ROWS
            rows = rows[: limits.FETCH_ROWS]
            break
        if not nxt:
            break
        if not isinstance(nxt, str) or not nxt.startswith(limits.FETCH_PATH_PREFIX):
            raise QsarError("fetch_failed", "ChEMBL returned an unexpected answer.", 502)
        url = nxt
    if not rows:
        raise QsarError("no_data", "ChEMBL has no usable activity records for this target and type.", 422)
    release = _release(session)
    with dest.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(rows)
    return FetchInfo(rows=len(rows), truncated=truncated, release=release)


def attribution(target: str, activity_type: str, release: str | None, retrieved: str) -> str:
    """The text that travels with every result derived from ChEMBL data (result JSON, report, figures).
    The first sentence is the short form printed on figures."""
    rel = f", release {release}" if release else ", release not reported"
    return (
        f"Data from ChEMBL (target {target}{rel}), licensed {limits.LICENSE_NAME}. "
        f"Licence: {limits.LICENSE_URL} . Source: {limits.CHEMBL_URL} ; {activity_type} records retrieved {retrieved}. "
        "The model and report are derived from this data; the licence's attribution and share-alike terms may apply "
        "to sharing them."
    )
