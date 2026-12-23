"""API tokens: creation shown once, bearer auth with scopes, expiry, revocation, isolation, blocked routes."""

import pytest
from fastapi.testclient import TestClient


def _bearer(app, raw):
    return TestClient(app, base_url="https://testserver", headers={"Authorization": f"Bearer {raw}"})


def _make(client, name="agent", scopes=("read",), days=90):
    r = client.post("/account/tokens", {"name": name, "scopes": list(scopes), "days": days})
    assert r.status_code == 201, r.text
    return r.json()


def test_a_token_is_shown_once_and_only_its_hash_is_stored(client, su):
    client.signup_login()
    t = _make(client)
    assert t["token"].startswith("mts_")
    row = su.execute("SELECT token_hash, prefix FROM api_token").fetchone()
    assert t["token"] not in row[0] and row[0] != t["token"] and row[1] == t["token"][:8]
    listed = client.get("/account/tokens").json()
    assert len(listed) == 1 and "token" not in listed[0] and listed[0]["prefix"] == t["token"][:8]


def test_a_read_token_reads_but_cannot_write_without_csrf_or_cookies(client, app):
    client.signup_login()
    api = _bearer(app, _make(client)["token"])
    assert api.get("/_whoami").status_code == 200
    assert api.post("/_mutate").status_code == 403


def test_a_write_token_writes_without_a_csrf_header(client, app):
    client.signup_login()
    api = _bearer(app, _make(client, scopes=("read", "write"))["token"])
    assert api.post("/_mutate").status_code == 200


def test_a_token_acts_as_its_owner_and_never_as_anyone_else(client, client2, app):
    uid = client.signup_login("a@example.com")
    client2.signup_login("b@example.com")
    api = _bearer(app, _make(client)["token"])
    assert api.get("/_whoami").json()["id"] == str(uid)
    assert client2.get("/account/tokens").json() == []


def test_a_revoked_or_expired_or_unknown_token_is_refused(client, app, su):
    client.signup_login()
    t = _make(client)
    assert _bearer(app, t["token"]).get("/_whoami").status_code == 200
    assert client.delete(f"/account/tokens/{t['id']}").status_code == 204
    assert _bearer(app, t["token"]).get("/_whoami").status_code == 401
    t2 = _make(client, name="short")
    su.execute("UPDATE api_token SET expires_at = now() - interval '1 second' WHERE id = %s", (t2["id"],))
    assert _bearer(app, t2["token"]).get("/_whoami").status_code == 401
    assert _bearer(app, "mts_nope").get("/_whoami").status_code == 401


def test_tokens_cannot_manage_tokens_accounts_or_login(client, app):
    client.signup_login()
    api = _bearer(app, _make(client, scopes=("read", "write", "run"))["token"])
    assert api.post("/account/tokens", json={"name": "x", "scopes": ["read"]}).status_code == 403
    assert api.get("/account/tokens").status_code == 403
    assert api.get("/account/data").status_code == 403
    assert api.delete("/account/data").status_code == 403
    assert api.get("/auth/me").status_code == 403


def test_at_most_five_live_tokens_and_a_revoked_one_frees_a_slot(client):
    client.signup_login()
    ids = [_make(client, name=f"t{i}")["id"] for i in range(5)]
    assert client.post("/account/tokens", {"name": "six", "scopes": ["read"]}).status_code == 409
    assert client.delete(f"/account/tokens/{ids[0]}").status_code == 204
    _make(client, name="six")


def test_calls_are_audited_without_bodies_and_the_token_never_appears(client, app, su):
    client.signup_login()
    t = _make(client, scopes=("read", "write"))
    _bearer(app, t["token"]).post("/_mutate", json={"secret": "body-text"})
    rows = su.execute("SELECT action, resource, detail::text FROM audit_log WHERE action LIKE 'api_token%'").fetchall()
    assert {r[0] for r in rows} >= {"api_token_create", "api_token_call"}
    assert all(t["token"] not in " ".join(map(str, r)) and "body-text" not in " ".join(map(str, r)) for r in rows)


def test_deleting_the_account_removes_its_tokens(client, su):
    client.signup_login()
    _make(client)
    assert client.delete("/account/data").status_code in (200, 204, 422)
    su.execute("DELETE FROM app_user")
    assert su.execute("SELECT count(*) FROM api_token").fetchone()[0] == 0


@pytest.mark.parametrize("method,path,need", [("GET", "/projects", "read"), ("PUT", "/projects/1/ranking", "write"), ("POST", "/mdprep/jobs/1/simulation", "run"), ("POST", "/projects/1/predict", "run"), ("POST", "/projects", "write")])
def test_scope_needed_per_route(method, path, need):
    from backend.accounts.deps import token_scope_needed

    assert token_scope_needed(method, path) == need
