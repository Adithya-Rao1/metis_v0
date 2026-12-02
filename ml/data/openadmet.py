"""OpenADMET open datasets (huggingface.co/openadmet): fetch on an explicit flag, cache as the loader expects.

Only https hosts under huggingface.co / hf.co are contacted, redirects included. The sha256 of every raw file
and the cleaning report are saved next to the cache file, so a trained model can be traced to the exact bytes
it used."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from ml.data.clean import clean_dataset
from ml.data.loader import cache_path
from ml.data.manifest import assert_loadable

ALLOWED_HOSTS = ("huggingface.co", "hf.co")
MAX_BYTES = 50_000_000
_HF = "https://huggingface.co/datasets/openadmet/"
_EXRX = (
    _HF + "openadmet-expansionrx-challenge-data/resolve/main/expansion_data_train.csv",
    _HF + "openadmet-expansionrx-challenge-data/resolve/main/expansion_data_test.csv",
)
_CYP = (
    _HF + "cyp-challenge-train-test/resolve/main/cyp-challenge-TRAIN_inhibition.csv",
    _HF + "cyp-challenge-train-test/resolve/main/cyp-challenge-TEST-UNBLINDED_inhibition.csv",
)


@dataclass(frozen=True)
class Spec:
    urls: tuple[str, ...]
    smiles_col: str
    label_col: str
    log10: bool  # train on log10(value); non-positive values cannot be logged and are dropped


def _exrx(col: str, log10: bool = True) -> Spec:
    return Spec(_EXRX, "SMILES", col, log10)


SPECS: dict[str, Spec] = {
    "OADMET_LogD": _exrx("LogD", log10=False),
    "OADMET_KSOL": _exrx("KSOL"),
    "OADMET_HLM": _exrx("HLM CLint"),
    "OADMET_MLM": _exrx("MLM CLint"),
    "OADMET_Caco2_Papp": _exrx("Caco-2 Permeability Papp A>B"),
    "OADMET_Caco2_Efflux": _exrx("Caco-2 Permeability Efflux"),
    "OADMET_MPPB": _exrx("MPPB"),
    **{
        f"OADMET_{c}": Spec(_CYP, "SMILES", f"{c}_pIC50_direct_inhibition", False)
        for c in ("CYP1A2", "CYP2C9", "CYP2D6", "CYP3A4")
    },
}


def _host_ok(url: str) -> bool:
    u = urlparse(url)
    h = u.hostname or ""
    return u.scheme == "https" and any(h == s or h.endswith("." + s) for s in ALLOWED_HOSTS)


class _SameFamilyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _host_ok(newurl):
            raise ValueError(f"refusing redirect to {urlparse(newurl).hostname!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, timeout: float = 120.0) -> bytes:
    if not _host_ok(url):
        raise ValueError(f"only https {ALLOWED_HOSTS} may be contacted, got {url!r}")
    opener = urllib.request.build_opener(_SameFamilyRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": "metis-data"})  # noqa: S310 - https host checked
    with opener.open(request, timeout=timeout) as r:  # noqa: S310 - redirects are checked by the handler
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{url} is larger than {MAX_BYTES} bytes")
    return data


def prepare(dataset_id: str, cache_dir: Path | str = "data", get=fetch, today: date | None = None) -> Path:
    """Fetch the raw files, select and transform one endpoint, clean it, write <cache>/<id>.csv (Drug,Y) and
    <cache>/<id>.meta.json. Loading is allowed for pending datasets; the manifest still gates training."""
    if dataset_id not in SPECS:
        raise ValueError(f"{dataset_id} is not an OpenADMET dataset")
    assert_loadable(dataset_id)
    spec = SPECS[dataset_id]
    records: list[tuple[str, float]] = []
    sources = []
    counts = {"rows_in": 0, "label_missing_or_not_numeric": 0, "nonpositive_for_log10": 0}
    for url in spec.urls:
        raw = get(url)
        sources.append({"url": url, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
        missing = {spec.smiles_col, spec.label_col} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{url}: missing column(s) {sorted(missing)}")
        for row in reader:
            counts["rows_in"] += 1
            try:
                y = float((row[spec.label_col] or "").strip())
            except ValueError:
                y = float("nan")
            if not math.isfinite(y):
                counts["label_missing_or_not_numeric"] += 1
                continue
            if spec.log10:
                if y <= 0:
                    counts["nonpositive_for_log10"] += 1
                    continue
                y = math.log10(y)
            records.append((row[spec.smiles_col], y))
    rows, rep = clean_dataset(records, "regression")
    if not rows:
        raise ValueError(f"{dataset_id}: no usable rows after cleaning")
    out = cache_path(dataset_id, cache_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Drug", "Y"])
        w.writerows((r["smiles"], repr(r["label"])) for r in rows)
    meta = {
        "dataset_id": dataset_id,
        "retrieved": (today or date.today()).isoformat(),
        "label_column": spec.label_col,
        "log10": spec.log10,
        "sources": sources,
        "selection": counts,
        "cleaning": rep.as_dict(),
    }
    out.with_suffix(".meta.json").write_text(json.dumps(meta, indent=1))
    return out
