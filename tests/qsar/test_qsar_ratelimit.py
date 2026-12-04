"""Per-user rate limits on the /qsar routes that start work (real Postgres buckets, the accounts limiter)."""

from __future__ import annotations

import os
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from qsar_support import csv_body
from sqlalchemy.engine import make_url

os.environ.setdefault("METIS_SECRET_KEY", "test-only-secret-key-0123456789abcdefghij")
os.environ["METIS_ENV"] = "test"

from backend.accounts.config import AccountsConfig  # noqa: E402
from backend.core.db import make_engine, make_session_factory  # noqa: E402
from backend.core.migrate import apply_migrations  # noqa: E402
from backend.core.settings import get_settings  # noqa: E402
from backend.qsar import router, runner, store  # noqa: E402
from backend.qsar.auth import current_user  # noqa: E402
from backend.schemas.interfaces import UserCtx  # noqa: E402


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    external = os.environ.get("METIS_TEST_PG_URI")
    if external:
        uri, srv = external, None
    else:
        import pgserver

        srv = pgserver.get_server(tmp_path_factory.mktemp("pgqs"), cleanup_mode="stop")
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
def client(factory, pg, tmp_path, monkeypatch):
    monkeypatch.setenv("METIS_QSAR_ROOT", str(tmp_path / "q"))
    monkeypatch.setenv("METIS_QSAR_FETCH", "1")
    monkeypatch.setattr(runner, "submit", lambda d: store.update_meta(d, state="done"))  # never "active"
    monkeypatch.setattr(runner, "has_room", lambda: True)
    monkeypatch.setattr(runner, "run_predict", lambda o, j, s: [])
    with psycopg.connect(pg, autocommit=True) as c:
        c.execute("TRUNCATE rate_limit_bucket")
    a = FastAPI()
    a.include_router(router)
    a.state.session_factory = factory
    a.state.accounts_config = AccountsConfig(
        rl_qsar_user=(3, 600), rl_qsar_predict_user=(4, 600), rl_qsar_fetch_user=(2, 600), signup_mode="open"
    )

    def who(x_test_user: str | None = Header(default=None)):
        if not x_test_user:
            raise HTTPException(401, "not_authenticated")
        return UserCtx(id=UUID(x_test_user), tier="free", email_verified=True)

    a.dependency_overrides[current_user] = who
    return TestClient(a)


def _job(c, u, body=None):
    return c.post("/qsar/jobs", json=body if body is not None else {}, headers={"x-test-user": str(u)})


def test_job_creation_is_limited_per_user_with_retry_after(client):
    u = uuid4()
    assert [_job(client, u).status_code for _ in range(3)] == [422, 422, 422]  # reach the route (empty body)
    r = _job(client, u)
    assert (
        r.status_code == 429
        and r.json()["detail"] == "rate_limited"
        and 1 <= int(r.headers["retry-after"]) <= 600
    )
    assert _job(client, uuid4()).status_code == 422  # another user is unaffected


def test_unauthenticated_requests_are_401_and_spend_nothing(client):
    for _ in range(10):
        assert client.post("/qsar/jobs", json={}).status_code == 401
    assert _job(client, uuid4()).status_code == 422


def test_predictions_have_their_own_bucket(client):
    u, h = uuid4(), None
    h = {"x-test-user": str(u)}
    jid = uuid4().hex
    for _ in range(3):
        _job(client, u)  # exhaust the job bucket
    assert _job(client, u).status_code == 429
    codes = [client.post(f"/qsar/jobs/{jid}/predict", json={}, headers=h).status_code for _ in range(5)]
    assert codes == [422, 422, 422, 422, 429]


def test_chembl_jobs_spend_the_fetch_bucket_and_csv_jobs_do_not(client):
    chembl = {"source": "chembl", "chembl_target": "CHEMBL203"}
    u = (
        uuid4()
    )  # job bucket 3, fetch bucket 2: the third valid fetch passes the job bucket and fails the fetch bucket
    r = [_job(client, u, chembl) for _ in range(3)]
    assert [x.status_code for x in r] == [202, 202, 429] and r[2].json()["detail"] == "rate_limited"
    # an invalid target does not spend the fetch bucket (it does spend the job bucket): 1 bad + 2 valid all pass
    v = uuid4()
    assert _job(client, v, {"source": "chembl", "chembl_target": "bad"}).status_code == 422
    assert [_job(client, v, chembl).status_code for _ in range(2)] == [202, 202]
    # csv jobs never touch the fetch bucket
    w = uuid4()
    assert [_job(client, w, csv_body()).status_code for _ in range(3)] == [202, 202, 202]
