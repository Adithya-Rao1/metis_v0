"""Invite-only sign-up: allowlist gating, uniform responses, safe defaults."""

import pytest

from backend.accounts.config import AccountsConfig, invite_entries, signup_allowed

TERMS = "2026-01"


def _app_with(app, **kw):
    app.state.accounts_config = AccountsConfig(bcrypt_cost=4, terms_version=TERMS, cookie_secure=True, **kw)
    return app


def count(su, sql):
    return su.execute(sql).fetchone()[0]


def test_default_mode_is_allowlist_and_empty_means_nobody(monkeypatch):
    monkeypatch.delenv("METIS_SIGNUP_MODE", raising=False)
    monkeypatch.delenv("METIS_INVITE_ALLOWLIST", raising=False)
    monkeypatch.delenv("METIS_INVITE_ALLOWLIST_FILE", raising=False)
    c = AccountsConfig()
    assert c.signup_mode == "allowlist"
    assert not signup_allowed(c, "a@example.test")


def test_env_vars_and_invalid_mode(monkeypatch):
    monkeypatch.setenv("METIS_SIGNUP_MODE", "open")
    assert AccountsConfig().signup_mode == "open"
    monkeypatch.setenv("METIS_SIGNUP_MODE", "wide-open")
    with pytest.raises(ValueError):
        AccountsConfig()
    monkeypatch.setenv("METIS_SIGNUP_MODE", "allowlist")
    monkeypatch.setenv("METIS_INVITE_ALLOWLIST", "A@Example.test, b@example.test\nc@example.test")
    assert invite_entries(AccountsConfig()) == {"a@example.test", "b@example.test", "c@example.test"}


def test_file_allowlist_wildcards_ignored_and_missing_file_fails_closed(tmp_path):
    f = tmp_path / "invites.txt"
    f.write_text("file@example.test\n@example.org\n*@example.test\n")
    c = AccountsConfig(invite_allowlist="x@example.test", invite_allowlist_file=str(f))
    assert invite_entries(c) == {"x@example.test", "file@example.test"}
    assert not signup_allowed(c, "anyone@example.org")
    gone = AccountsConfig(invite_allowlist_file=str(tmp_path / "nope"))
    assert invite_entries(gone) == frozenset()


def test_allowed_address_registers_with_case_and_whitespace_variants(app, su, client):
    _app_with(app, signup_mode="allowlist", invite_allowlist="Invited@Example.test")
    c = type(client)(app)
    assert c.register("  INVITED@example.TEST ").status_code == 202
    assert count(su, "SELECT count(*) FROM app_user") == 1
    assert [k for k, _, _ in app.state.mailer.outbox] == ["verify"]
    assert c.verify("invited@example.test").status_code == 200


def test_non_allowlisted_creates_nothing_and_sends_nothing(app, su, client):
    _app_with(app, signup_mode="allowlist", invite_allowlist="invited@example.test")
    c = type(client)(app)
    r = c.register("stranger@example.test")
    assert r.status_code == 202
    assert count(su, "SELECT count(*) FROM app_user") == 0
    assert app.state.mailer.outbox == []
    assert count(su, "SELECT count(*) FROM audit_log WHERE action='register'") == 0


def test_empty_allowlist_nobody_registers(app, su, client):
    _app_with(app, signup_mode="allowlist", invite_allowlist="")
    c = type(client)(app)
    assert c.register("a@example.test").status_code == 202
    assert count(su, "SELECT count(*) FROM app_user") == 0
    assert app.state.mailer.outbox == []


def test_open_mode_registers_anyone(app, su, client):
    _app_with(app, signup_mode="open")
    c = type(client)(app)
    assert c.register("anyone@example.test").status_code == 202
    assert count(su, "SELECT count(*) FROM app_user") == 1


def test_responses_byte_identical_for_allowed_not_allowed_and_already_registered(app, su, client):
    _app_with(app, signup_mode="allowlist", invite_allowlist="in@example.test, dup@example.test")
    first, second = client, type(client)(app)
    # make dup@ a verified account first
    assert first.register("dup@example.test").status_code == 202
    assert first.verify("dup@example.test").status_code == 200
    app.state.mailer.outbox.clear()

    allowed = second.register("in@example.test")
    denied = second.register("out@example.test")
    existing = second.register("dup@example.test")
    assert allowed.status_code == denied.status_code == existing.status_code == 202
    assert allowed.content == denied.content == existing.content
    assert {k: v for k, v in allowed.headers.items() if k.lower() not in ("set-cookie",)} == {
        k: v for k, v in denied.headers.items() if k.lower() not in ("set-cookie",)
    }
    kinds = [(k, e) for k, e, _ in app.state.mailer.outbox]
    assert ("verify", "in@example.test") in kinds
    assert ("exists", "dup@example.test") in kinds
    assert not [1 for _, e in kinds if e == "out@example.test"]
    assert count(su, "SELECT count(*) FROM app_user") == 2  # dup + in only
