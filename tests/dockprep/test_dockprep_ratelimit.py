"""Per-user rate limit on the /dockprep routes that start work (real Postgres buckets, the accounts limiter)."""

from __future__ import annotations

import os
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

os.environ.setdefault("METIS_SECRET_KEY", "test-only-secret-key-0123456789abcdefghij")
os.environ["METIS_ENV"] = "test"

from backend.accounts.config import AccountsConfig  # noqa: E402
from backend.core.db import make_engine, make_session_factory  # noqa: E402
from backend.core.migrate import apply_migrations  # noqa: E402
from backend.core.settings import get_settings  # noqa: E402
from backend.dockprep import router  # noqa: E402
from backend.dockprep.auth import current_user  # noqa: E402
from backend.schemas.interfaces import UserCtx  # noqa: E402

LIMITED = ("ligands", "proteins", "sites")


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    external = os.environ.get("METIS_TEST_PG_URI")
    if external:
        uri, srv = external, None
    else:
        import pgserver

        srv = pgserver.get_server(tmp_path_factory.mktemp("pgdr"), cleanup_mode="stop")
        uri = srv.get_uri()
    apply_migrations(uri)
    with psycopg.connect(uri, autocommit=True) as c:
        c.execute("DROP ROLE IF EXISTS metis_app_login")
        c.execute("CREATE ROLE metis_app_login LOGIN PASSWORD 'test-only' IN ROLE metis_app")
    yield uri
    if srv:
        srv.cleanup()


@pytest.fixture(scope="module")
def factory(pg):
    u = make_url(pg.replace("postgresql://", "postgresql+psycopg://", 1))
    url = u.set(username="metis_app_login", password="test-only").render_as_string(hide_password=False)
    get_settings.cache_clear()
    return make_session_factory(make_engine(url))


@pytest.fixture
def app(factory, pg):
    with psycopg.connect(pg, autocommit=True) as c:
        c.execute("TRUNCATE rate_limit_bucket")
    a = FastAPI()
    a.include_router(router)
    a.state.session_factory = factory
    a.state.accounts_config = AccountsConfig(
        rl_dockprep_user=(3, 600), rl_depiction_user=(5, 600), signup_mode="open"
    )

    def who(x_test_user: str | None = Header(default=None)):
        if not x_test_user:
            raise HTTPException(401, "not_authenticated")
        return UserCtx(id=UUID(x_test_user), tier="free", email_verified=True)

    a.dependency_overrides[current_user] = who
    return a


@pytest.fixture
def client(app):
    return TestClient(app)


def _hit(client, user, path="ligands"):
    # an empty body fails validation (422) after the limiter ran, so no sandbox work is started
    return client.post(f"/dockprep/{path}", json={}, headers={"x-test-user": str(user)})


def test_under_the_limit_requests_reach_the_route(client):
    u = uuid4()
    assert [_hit(client, u).status_code for _ in range(3)] == [422, 422, 422]


def test_over_the_limit_is_429_with_retry_after(client):
    u = uuid4()
    for _ in range(3):
        _hit(client, u)
    r = _hit(client, u)
    assert r.status_code == 429
    assert r.json()["detail"] == "rate_limited"
    assert 1 <= int(r.headers["retry-after"]) <= 600


def test_limit_is_shared_across_the_work_routes(client):
    u = uuid4()
    for p in LIMITED:
        assert _hit(client, u, p).status_code == 422
    assert all(_hit(client, u, p).status_code == 429 for p in LIMITED)


def test_limit_is_per_user_not_global(client):
    a, b = uuid4(), uuid4()
    for _ in range(4):
        _hit(client, a)
    assert _hit(client, a).status_code == 429
    assert _hit(client, b).status_code == 422
    assert _hit(client, uuid4()).status_code == 422


def test_unauthenticated_is_401_and_never_429(client):
    for _ in range(10):
        for p in LIMITED:
            assert client.post(f"/dockprep/{p}", json={}).status_code == 401


def test_unauthenticated_requests_do_not_consume_a_users_budget(client):
    u = uuid4()
    for _ in range(10):
        client.post("/dockprep/ligands", json={})
    assert _hit(client, u).status_code == 422


@pytest.mark.parametrize("path", ["depiction", "ligands/depiction"])
def test_depiction_has_its_own_limit(client, path):
    u = uuid4()
    assert [_hit(client, u, path).status_code for _ in range(5)] == [422] * 5
    r = _hit(client, u, path)
    assert r.status_code == 429 and r.json()["detail"] == "rate_limited"


def test_depiction_and_work_budgets_are_separate(client):
    u = uuid4()
    for _ in range(6):
        _hit(client, u, "depiction")  # exhausts the depiction bucket (5)
    assert _hit(client, u, "ligands").status_code == 422  # work bucket untouched
    for _ in range(2):
        _hit(client, u, "ligands")
    assert _hit(client, u, "ligands").status_code == 429
    assert _hit(client, uuid4(), "depiction").status_code == 422  # other users unaffected


def test_default_setting():
    assert AccountsConfig().rl_dockprep_user == (30, 900)
    assert AccountsConfig().rl_depiction_user == (300, 900)


def test_depiction_setting_uses_the_window_validator(monkeypatch):
    monkeypatch.setenv("METIS_ACCOUNTS_RL_DEPICTION_USER", "[10, 99999]")
    with pytest.raises(ValueError, match="rl_depiction_user"):
        AccountsConfig()
