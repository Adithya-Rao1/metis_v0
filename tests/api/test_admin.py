"""Owner dashboard routes against real Postgres: access control (plain 404), counts, no content in responses, audit rows."""

import importlib
import uuid

import pytest
from api_support import H
from test_predict_export_ranking import run_job

from backend.accounts.config import AccountsConfig
from backend.accounts.deps import Session_, get_factory
from backend.schemas.interfaces import UserCtx

ADMIN_ROUTER = importlib.import_module(
    "backend.admin.router"
)  # the package attribute `router` is the APIRouter
SECRET_NAME = "Zq-secret-project"
SECRET_SMILES = ["CC(C)(C)OC(=O)NCCc1ccccc1", "CCOC(=O)c1ccccc1N"]
SECRET_LABEL = "Zq-secret-label"
ROUTES = ("/admin/overview", "/admin/users")
USER_FIELDS = {
    "email",
    "joined_at",
    "email_verified",
    "tier",
    "projects",
    "compounds",
    "predictions",
    "last_active",
}


@pytest.fixture
def admin(app, factory, monkeypatch):
    """Allowlist a@example.org (mixed case in the setting) and let a test choose who the session is."""
    app.state.accounts_config = AccountsConfig(admin_emails="x@y.org; A@Example.ORG")
    app.dependency_overrides[get_factory] = lambda: factory

    def sign_in(ctx: UserCtx, email: str) -> None:
        sess = Session_(ctx, uuid.uuid4(), 0, email)
        monkeypatch.setattr(ADMIN_ROUTER, "authed_session", lambda request: sess)

    return sign_in


@pytest.fixture
def seeded(client, queue, su, users):
    """User a: one project, 2 compounds, 2 endpoints (4 predictions), 1 job. User b: one project, then soft-deleted."""
    pid = client.post("/projects", json={"name": SECRET_NAME}, headers=H("a")).json()["id"]
    r = client.post(
        f"/projects/{pid}/compounds", json={"format": "smiles", "smiles": SECRET_SMILES}, headers=H("a")
    )
    assert r.status_code == 201, r.text
    su.execute("UPDATE compound SET label = %s WHERE project_id = %s", (SECRET_LABEL, pid))
    run_job(client, queue, pid)
    pid_b = client.post("/projects", json={"name": "b-project"}, headers=H("b")).json()["id"]
    client.post(f"/projects/{pid_b}/compounds", json={"smiles": ["CCO"]}, headers=H("b"))
    su.execute("UPDATE app_user SET deleted_at = now() WHERE id = %s", (users["b"].id,))


@pytest.mark.parametrize("route", ROUTES)
def test_logged_out_gets_plain_404(client, admin, route):
    r = client.get(route)
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}


@pytest.mark.parametrize("route", ROUTES)
def test_verified_non_admin_gets_404(client, admin, users, route):
    admin(users["edu"], "e@example.edu")
    assert client.get(route).status_code == 404


@pytest.mark.parametrize("route", ROUTES)
def test_unverified_allowlisted_user_gets_404(client, admin, users, route):
    admin(UserCtx(id=users["a"].id, tier="free", email_verified=False), "a@example.org")
    assert client.get(route).status_code == 404


@pytest.mark.parametrize("route", ROUTES)
def test_empty_setting_means_nobody(client, admin, app, users, route):
    app.state.accounts_config = AccountsConfig(admin_emails="")
    admin(users["a"], "a@example.org")
    assert client.get(route).status_code == 404


@pytest.mark.parametrize("route", ROUTES)
def test_allowlisted_verified_user_gets_200(client, admin, users, route):
    admin(users["a"], "a@example.org")
    r = client.get(route)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


def test_overview_counts_exclude_deleted_users(client, admin, users, seeded):
    admin(users["a"], "a@example.org")
    o = client.get("/admin/overview").json()
    assert o["accounts_total"] == 2 and o["accounts_verified"] == 2
    assert o["accounts_by_tier"] == {"free": 1, "edu": 1, "paid": 0}
    assert (o["projects_total"], o["compounds_total"], o["predictions_total"]) == (1, 2, 4)
    assert o["predictions_by_endpoint"] == {"logd": 2, "ames": 2}
    assert (o["active_users_7d"], o["active_users_30d"]) == (1, 1)
    assert o["jobs_by_kind_state_30d"] == [{"kind": "predict", "state": "succeeded", "count": 1}]
    days = o["signups_by_day"]
    assert len(days) == 30 and days == sorted(days, key=lambda d: d["day"])
    assert sum(d["count"] for d in days) == 2 and days[-1]["count"] == 2


def test_users_rows_are_declared_fields_only_and_newest_first(client, admin, users, seeded):
    admin(users["a"], "a@example.org")
    rows = client.get("/admin/users").json()["users"]
    assert [r["email"] for r in rows] == ["e@example.edu", "a@example.org"]
    assert all(set(r) == USER_FIELDS for r in rows)
    edu, a = rows
    assert (edu["projects"], edu["last_active"]) == (0, None)
    assert (a["projects"], a["compounds"], a["predictions"], a["tier"], a["email_verified"]) == (
        1,
        2,
        4,
        "free",
        True,
    )
    assert a["last_active"] is not None


@pytest.mark.parametrize("route", ROUTES)
def test_responses_carry_no_content(client, admin, users, seeded, route):
    admin(users["a"], "a@example.org")
    text = client.get(route).text
    for secret in (SECRET_NAME, SECRET_LABEL, "b-project", *SECRET_SMILES, "CCO"):
        assert secret not in text


def test_each_view_writes_one_audit_row_without_detail(client, admin, users, su):
    admin(users["a"], "a@example.org")
    for route in ROUTES:
        assert client.get(route).status_code == 200
    rows = su.execute(
        "SELECT resource, detail FROM audit_log WHERE action = 'admin_view' AND actor_id = %s ORDER BY id",
        (users["a"].id,),
    ).fetchall()
    assert rows == [("overview", {}), ("users", {})]


def test_refused_requests_write_no_audit_row(client, admin, users, su):
    admin(users["edu"], "e@example.edu")
    client.get("/admin/overview")
    assert (
        su.execute(
            "SELECT count(*) FROM audit_log WHERE action = 'admin_view' AND actor_id = %s", (users["edu"].id,)
        ).fetchone()[0]
        == 0
    )
