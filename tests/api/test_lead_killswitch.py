"""Launch flag: Lead Studio is not mounted unless METIS_ENABLE_LEAD_STUDIO is true (default off)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app

LEAD_PATHS = [
    "/lead/",
    "/lead/api/targets",
    "/lead/library",
    "/lead/profiles",
    "/lead/runs",
    "/lead/anything",
]


def _client(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("METIS_ENABLE_LEAD_STUDIO", raising=False)
    else:
        monkeypatch.setenv("METIS_ENABLE_LEAD_STUDIO", value)
    return TestClient(create_app())


@pytest.mark.parametrize("value", [None, "", "0", "false", "no"])
def test_lead_routes_404_when_disabled(monkeypatch, value):
    c = _client(monkeypatch, value)
    for path in LEAD_PATHS:
        for method in ("get", "post"):
            assert getattr(c, method)(path).status_code == 404, (method, path)
    assert c.get("/config").json()["lead_studio"] is False
    assert c.get("/health").status_code == 200


@pytest.mark.parametrize("value", ["1", "true", "TRUE"])
def test_lead_mounted_when_enabled(monkeypatch, value):
    c = _client(monkeypatch, value)
    # mounted: these need a Metis session, so 401 (not the 404 of an unmounted path)
    assert c.get("/lead/profiles").status_code == 401
    assert c.get("/lead/api/targets").status_code == 401
    assert c.get("/config").json()["lead_studio"] is True


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("0", False), ("1", True), ("true", True)])
def test_config_reports_the_attribution_flag(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("METIS_ENABLE_ATTRIBUTION", raising=False)
    else:
        monkeypatch.setenv("METIS_ENABLE_ATTRIBUTION", value)
    assert TestClient(create_app()).get("/config").json()["attribution"] is expected
