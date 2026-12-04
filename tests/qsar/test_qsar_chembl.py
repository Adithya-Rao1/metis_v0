"""ChEMBL download: off by default, allowlisted host, validated ids, bounded retries and size, attribution."""

from __future__ import annotations

import csv
import json

import pytest

from backend.qsar import chembl, limits
from backend.qsar.errors import QsarError

PREFIX = limits.FETCH_PATH_PREFIX


def _act(i, typ="IC50", smi=None):
    return {
        "molecule_chembl_id": f"CHEMBL{i}",
        "canonical_smiles": smi or f"CCOc1ccccc1{'C' * (i % 5)}",
        "standard_type": typ,
        "standard_relation": "=",
        "standard_value": "12.5",
        "standard_units": "nM",
        "assay_chembl_id": f"CHEMBL_A{i % 7}",
    }


class FakeNet:
    """Stands in for the network: records every URL; pages of `per_page` activities up to `total`."""

    def __init__(self, total=450, per_page=200, release="ChEMBL_34", fail=None, typ="IC50"):
        self.urls: list[str] = []
        self.total, self.per_page, self.release, self.fail, self.typ = total, per_page, release, fail, typ

    def __call__(self, url: str, max_bytes: int, timeout: float) -> bytes:
        self.urls.append(url)
        if self.fail:
            raise self.fail()
        if url.endswith("status.json"):
            return json.dumps({"chembl_db_version": self.release}).encode()
        offset = int(url.split("offset=")[1]) if "offset=" in url else 0
        n = min(self.per_page, self.total - offset)
        nxt = f"{PREFIX}activity.json?offset={offset + n}" if offset + n < self.total else None
        return json.dumps(
            {"activities": [_act(offset + i, self.typ) for i in range(n)], "page_meta": {"next": nxt}}
        ).encode()


@pytest.fixture(autouse=True)
def fetch_on(monkeypatch):
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")


def _fetch(tmp_path, net, target="CHEMBL203", typ="IC50", **kw):
    return chembl.fetch_activities(
        target, typ, tmp_path / "raw.csv", http_get=net, sleep=lambda s: None, **kw
    )


def test_fetch_is_off_unless_the_switch_is_exactly_1(tmp_path, monkeypatch):
    net = FakeNet()
    for v in (None, "", "0", "true", "yes"):
        if v is None:
            monkeypatch.delenv("METIS_QSAR_FETCH", raising=False)
        else:
            monkeypatch.setenv("METIS_QSAR_FETCH", v)
        with pytest.raises(QsarError) as e:
            _fetch(tmp_path, net)
        assert e.value.code == "fetch_disabled" and e.value.status == 503
    assert net.urls == []  # no request is made while it is off


@pytest.mark.parametrize(
    "bad", ["", "CHEMBL", "chembl203x", "CHEMBL203/../x", "CHEMBL203&limit=1", "203", "CHEMBL" + "9" * 13]
)
def test_target_id_must_match_the_pattern(tmp_path, bad):
    net = FakeNet()
    with pytest.raises(QsarError) as e:
        _fetch(tmp_path, net, target=bad)
    assert e.value.code == "bad_target" and net.urls == []


@pytest.mark.parametrize("bad", ["IC50&limit=1", "Potency", "ic50", "Ki ", ""])
def test_activity_type_is_an_allowlist(tmp_path, bad):
    net = FakeNet()
    with pytest.raises(QsarError):
        _fetch(tmp_path, net, typ=bad)
    assert net.urls == []


@pytest.mark.parametrize("typ", limits.ACTIVITY_TYPES)
def test_allowed_types_are_queried_with_that_type(tmp_path, typ):
    net = FakeNet(total=10, typ=typ)
    _fetch(tmp_path, net, typ=typ)
    assert f"standard_type={typ}" in net.urls[0] and "target_chembl_id=CHEMBL203" in net.urls[0]


def test_every_request_goes_to_the_allowlisted_https_host(tmp_path):
    net = FakeNet()
    info = _fetch(tmp_path, net)
    assert info.rows == 450 and info.release == "ChEMBL_34" and not info.truncated
    assert len(net.urls) == 4  # three activity pages and the release
    for u in net.urls:
        assert u.startswith("https://www.ebi.ac.uk/chembl/api/data/")
    rows = list(csv.reader((tmp_path / "raw.csv").open()))
    assert tuple(rows[0]) == chembl.COLUMNS and len(rows) == 451


@pytest.mark.parametrize(
    "url",
    [
        "http://www.ebi.ac.uk/chembl/api/data/x.json",
        "https://evil.example/chembl/api/data/x.json",
        "https://www.ebi.ac.uk.evil.example/chembl/api/data/x.json",
        "https://user@www.ebi.ac.uk/chembl/api/data/x.json",
        "https://www.ebi.ac.uk:8443/chembl/api/data/x.json",
        "https://www.ebi.ac.uk:evil/chembl/api/data/x.json",
        "https://www.ebi.ac.uk/other/x.json",
        "https://www.ebi.ac.uk/chembl/api/data/../../admin",
        "ftp://www.ebi.ac.uk/chembl/api/data/x",
    ],
)
def test_check_url_rejects_other_hosts_schemes_ports_and_paths(url):
    with pytest.raises(QsarError):
        chembl.check_url(url)


def test_a_next_link_that_leaves_the_host_is_not_followed(tmp_path):
    class Hostile(FakeNet):
        def __call__(self, url, max_bytes, timeout):
            self.urls.append(url)
            return json.dumps(
                {"activities": [_act(1)], "page_meta": {"next": "https://evil.example/chembl/api/data/steal"}}
            ).encode()

    net = Hostile()
    with pytest.raises(QsarError):
        _fetch(tmp_path, net)
    assert len(net.urls) == 1 and net.urls[0].startswith(
        "https://www.ebi.ac.uk/"
    )  # nothing sent to the other host


def test_retries_are_bounded_and_short(tmp_path):
    sleeps: list[float] = []
    net = FakeNet(fail=chembl.Transient)
    with pytest.raises(QsarError) as e:
        chembl.fetch_activities(
            "CHEMBL203", "IC50", tmp_path / "raw.csv", http_get=net, sleep=sleeps.append, clock=lambda: 0.0
        )
    assert e.value.code == "fetch_failed"
    assert len(net.urls) == limits.FETCH_RETRIES + 1  # one try plus the allowed retries, not 8
    assert sum(sleeps) <= 10  # seconds of waiting in total (the toolkit's own loop could wait 36 x 10 s)


def test_a_non_transient_error_is_not_retried(tmp_path):
    net = FakeNet(fail=lambda: QsarError("fetch_failed", "no", 502))
    with pytest.raises(QsarError):
        _fetch(tmp_path, net)
    assert len(net.urls) == 1


def test_wall_clock_budget_stops_the_download(tmp_path):
    t = [0.0]

    def clock():
        t[0] += 50.0  # every look at the clock costs 50 s
        return t[0]

    with pytest.raises(QsarError) as e:
        chembl.fetch_activities(
            "CHEMBL203", "IC50", tmp_path / "raw.csv", http_get=FakeNet(), clock=clock, sleep=lambda s: None
        )
    assert e.value.code == "fetch_failed" and e.value.status == 504


def test_request_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(limits, "FETCH_MAX_REQUESTS", 3)
    monkeypatch.setattr(limits, "FETCH_ROWS", 10**6)
    net = FakeNet(total=5000, per_page=10)
    with pytest.raises(QsarError):
        _fetch(tmp_path, net)
    assert len(net.urls) == 3


def test_row_cap_truncates_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(limits, "FETCH_ROWS", 300)
    info = _fetch(tmp_path, FakeNet(total=1000))
    assert info.rows == 300 and info.truncated
    assert len(list(csv.reader((tmp_path / "raw.csv").open()))) == 301


def test_byte_caps(tmp_path, monkeypatch):
    monkeypatch.setattr(limits, "FETCH_MAX_BYTES", 1500)
    monkeypatch.setattr(limits, "FETCH_ROWS", 10**6)
    with pytest.raises(QsarError) as e:
        _fetch(tmp_path, FakeNet(total=2000, per_page=50))
    assert e.value.code == "too_large"

    class Big(FakeNet):
        def __call__(self, url, max_bytes, timeout):
            return b"x" * (limits.FETCH_PAGE_BYTES + 1)

    with pytest.raises(QsarError) as e2:
        _fetch(tmp_path, Big())
    assert e2.value.code == "too_large"


def test_unreadable_or_unexpected_answers_are_refused(tmp_path):
    for body in (b"not json", b"[]", b'{"activities": "x", "page_meta": {}}', b'{"activities": []}'):

        class Bad(FakeNet):
            def __call__(self, url, max_bytes, timeout, _b=body):
                return _b

        with pytest.raises(QsarError):
            _fetch(tmp_path, Bad())


def test_no_records_is_a_clear_error(tmp_path):
    with pytest.raises(QsarError) as e:
        _fetch(tmp_path, FakeNet(total=0))
    assert e.value.code == "no_data"


def test_records_of_another_standard_type_are_dropped(tmp_path):
    class Mixed(FakeNet):
        def __call__(self, url, max_bytes, timeout):
            if url.endswith("status.json"):
                return b"{}"
            return json.dumps(
                {"activities": [_act(1), _act(2, "Potency"), _act(3)], "page_meta": {"next": None}}
            ).encode()

    info = _fetch(tmp_path, Mixed())
    assert info.rows == 2 and info.release is None


def test_a_missing_release_is_not_an_error_and_a_hostile_release_is_dropped(tmp_path):
    assert _fetch(tmp_path, FakeNet(total=5, release="<script>alert(1)</script>")).release is None


def test_attribution_carries_target_release_licence_and_link():
    a = chembl.attribution("CHEMBL203", "IC50", "ChEMBL_34", "2026-12-03")
    assert "CHEMBL203" in a and "ChEMBL_34" in a and "CC BY-SA 3.0" in a
    assert "https://creativecommons.org/licenses/by-sa/3.0/" in a and "https://www.ebi.ac.uk/chembl/" in a
    assert "release not reported" in chembl.attribution("CHEMBL203", "IC50", None, "2026-12-03")
    # the short form printed on figures is the first sentence and names the data source and licence
    assert "ChEMBL" in a.split(". ")[0] and "CC BY-SA 3.0" in a.split(". ")[0]
