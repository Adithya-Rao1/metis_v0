"""Invite-only sign-up: allowlist gating, uniform responses, safe defaults."""

import pytest

from backend.accounts.config import AccountsConfig, invite_entries, signup_allowed

TERMS = "2026-01"
PW = "correct horse battery"  # the accounts conftest password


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


def test_file_bom_comments_cap_and_non_utf8(tmp_path, caplog):
    f = tmp_path / "invites.txt"
    f.write_bytes(
        "﻿# invited by carol@x.com\nFirst@Example.test  # vouched by dave@y.org\n"
        "second@example.test;third@example.test\n#fourth@example.test\n".encode()
    )
    cfg = AccountsConfig(invite_allowlist_file=str(f))
    assert invite_entries(cfg) == {"first@example.test", "second@example.test", "third@example.test"}
    assert not signup_allowed(cfg, "carol@x.com") and not signup_allowed(cfg, "dave@y.org")

    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"ok@example.test\n\xff\xfe\x00 broken")
    with caplog.at_level("WARNING", logger="metis.accounts"):
        assert invite_entries(AccountsConfig(invite_allowlist_file=str(bad))) == frozenset()
    lines = [r.getMessage() for r in caplog.records if "allowlist" in r.getMessage()]
    assert len(lines) == 1 and "@" not in lines[0]

    big = tmp_path / "big.txt"
    big.write_text("a@example.test\n" + "# pad\n" * 200_000)
    assert big.stat().st_size > 1_000_000
    assert invite_entries(AccountsConfig(invite_allowlist_file=str(big))) == frozenset()


def test_file_is_cached_by_mtime_and_reparsed_on_change(tmp_path, monkeypatch):
    import backend.accounts.config as C

    f = tmp_path / "invites.txt"
    f.write_text("a@example.test\n")
    cfg = AccountsConfig(invite_allowlist_file=str(f))
    calls = []
    real = C._parse_invites
    monkeypatch.setattr(C, "_parse_invites", lambda raw: calls.append(raw) or real(raw))
    assert invite_entries(cfg) == {"a@example.test"}
    n = len(calls)
    assert invite_entries(cfg) == {"a@example.test"} and len(calls) == n + 1  # only the (empty) inline part
    f.write_text("a@example.test\nbb@example.test\n")
    assert invite_entries(cfg) == {"a@example.test", "bb@example.test"}


def test_create_app_refuses_an_invalid_signup_mode_or_rate_limit(monkeypatch):
    from pydantic import ValidationError

    from backend.main import create_app

    monkeypatch.setenv("METIS_SIGNUP_MODE", "wide-open")
    with pytest.raises(ValidationError):
        create_app()
    monkeypatch.delenv("METIS_SIGNUP_MODE")
    monkeypatch.setenv("METIS_ACCOUNTS_RL_LOGIN_IP", "[0,300]")
    with pytest.raises(ValidationError):
        create_app()
    monkeypatch.delenv("METIS_ACCOUNTS_RL_LOGIN_IP")
    monkeypatch.setenv("METIS_SIGNUP_MODE", "open")
    app = create_app()
    assert app.state.accounts_config.signup_mode == "open"


def test_lead_studio_flag_default_off_and_single_parser(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.core.settings import Settings, lead_studio_enabled
    from backend.main import create_app

    assert not hasattr(Settings(_env_file=None), "enable_lead_studio")
    monkeypatch.delenv("METIS_ENABLE_LEAD_STUDIO", raising=False)
    assert lead_studio_enabled() is False
    c = TestClient(create_app())
    assert c.get("/config").json()["lead_studio"] is False
    assert c.get("/lead/anything").status_code == 404


def test_a_withdrawn_invite_closes_domain_routes_but_not_the_account_or_erasure(app, su, client):
    _app_with(app, signup_mode="allowlist", invite_allowlist="in@example.test")
    client.signup_login("in@example.test")
    assert client.get("/_whoami").status_code == 200
    # the operator takes the address off the list: the account and its session stay, domain routes close
    _app_with(app, signup_mode="allowlist", invite_allowlist="someone-else@example.test")
    r = client.get("/_whoami")
    assert r.status_code == 403 and r.json()["detail"] == "invite_withdrawn"
    assert client.get("/account").status_code == 200  # the person can still see their account
    assert client.get("/account/data").status_code == 200  # export
    # adding the address back restores access, with nothing lost
    _app_with(app, signup_mode="allowlist", invite_allowlist="IN@example.test")
    assert client.get("/_whoami").status_code == 200


def test_a_withdrawn_user_can_still_erase_their_data(app, su, client):
    _app_with(app, signup_mode="allowlist", invite_allowlist="in@example.test")
    client.signup_login("in@example.test")
    _app_with(app, signup_mode="allowlist", invite_allowlist="")
    assert client.get("/_whoami").status_code == 403
    assert client.delete("/account/data", {"password": PW}).status_code == 200


def test_open_mode_never_withdraws(app, su, client):
    _app_with(app, signup_mode="open")
    client.signup_login("any@example.test")
    assert client.get("/_whoami").status_code == 200
