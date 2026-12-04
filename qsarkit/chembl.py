"""Download bioactivity records for one target from the ChEMBL web service. ChEMBL data is licensed CC BY-SA 3.0:
keep the attribution when you share results and do not commit the downloaded file into a repository with another licence."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import pandas as pd

BASE = "https://www.ebi.ac.uk"
HOST = "www.ebi.ac.uk"
API_PREFIX = "/chembl/api/data/"
TARGET_RE = re.compile(r"^CHEMBL[0-9]{1,12}$")
STANDARD_TYPES = ("IC50", "Ki", "Kd", "EC50")
MAX_PAGE_BYTES = 25 * 1024 * 1024
MAX_PAGES = 400  # pages followed per listing; a ChEMBL target has far fewer
FIELDS = [
    "molecule_chembl_id",
    "canonical_smiles",
    "standard_type",
    "standard_relation",
    "standard_value",
    "standard_units",
    "pchembl_value",
    "assay_chembl_id",
    "assay_type",
    "document_chembl_id",
]


def check_request(target: str, standard_type: str = "IC50") -> tuple[str, str]:
    """The target id and standard type are put into a URL: only the known shapes are accepted."""
    if not isinstance(target, str) or not TARGET_RE.match(target):
        raise ValueError("target must look like CHEMBL203")
    if standard_type not in STANDARD_TYPES:
        raise ValueError(f"standard_type must be one of {STANDARD_TYPES}")
    return target, standard_type


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # a redirect could leave the allowed host
        return None


def _http_get(url: str, retries: int = 3, pause: float = 2.0) -> dict:
    """GET one JSON page: https and www.ebi.ac.uk only, no redirects, size-capped. Retries only network errors,
    timeouts, 429 and 5xx, a few times with a short pause (a 4xx such as 404 is final)."""
    u = urlsplit(url)
    if u.scheme != "https" or u.hostname != HOST or not u.path.startswith(API_PREFIX):
        raise ValueError("URL is not a ChEMBL API address")
    opener = urllib.request.build_opener(_NoRedirect)
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "qsarkit"})  # noqa: S310
            with opener.open(req, timeout=30) as r:  # noqa: S310 - https and fixed host checked above
                body = r.read(MAX_PAGE_BYTES + 1)
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError("response too large")
            return json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
        time.sleep(pause * (attempt + 1))
    raise RuntimeError("unreachable")


def fetch_assay_confidence(target: str, get=_http_get) -> pd.DataFrame:
    """ChEMBL confidence score (9 = direct single protein target ... 0 = default) of every assay on `target`."""
    check_request(target)
    url = f"/chembl/api/data/assay.json?target_chembl_id={target}&limit=1000"
    rows = []
    for _ in range(MAX_PAGES):
        if not url:
            break
        page = get(BASE + url)
        rows += [
            {"assay_chembl_id": a["assay_chembl_id"], "confidence_score": a.get("confidence_score")}
            for a in page["assays"]
        ]
        url = page["page_meta"]["next"]
    return pd.DataFrame(rows, columns=["assay_chembl_id", "confidence_score"]).drop_duplicates("assay_chembl_id")


def add_confidence(df: pd.DataFrame, target: str, get=_http_get) -> pd.DataFrame:
    """`df` with a confidence_score column looked up by assay_chembl_id (NaN when the assay is not found)."""
    conf = fetch_assay_confidence(target, get)
    return df.drop(columns="confidence_score", errors="ignore").merge(conf, on="assay_chembl_id", how="left")


def fetch_activities(
    target: str, standard_type: str = "IC50", assay_type: str | None = "B", max_records: int = 50_000, get=_http_get
) -> pd.DataFrame:
    """Rows for `target` (a ChEMBL id such as CHEMBL203), with the assay confidence score. `get` is injectable for tests."""
    check_request(target, standard_type)
    if assay_type not in (None, "B", "F", "A", "T", "P", "U"):
        raise ValueError("assay_type is not a ChEMBL assay type letter")
    url = f"/chembl/api/data/activity.json?target_chembl_id={target}&standard_type={standard_type}&limit=200"
    if assay_type:
        url += f"&assay_type={assay_type}"
    rows = []
    for _ in range(MAX_PAGES):
        if not url or len(rows) >= max_records:
            break
        page = get(BASE + url)
        rows += [{f: a.get(f) for f in FIELDS} for a in page["activities"]]
        url = page["page_meta"]["next"]
    rows = rows[:max_records]  # the cap is exact, not rounded up to a whole page
    return add_confidence(pd.DataFrame(rows, columns=FIELDS), target, get)
