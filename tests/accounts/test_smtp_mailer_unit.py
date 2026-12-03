"""SmtpMailer against a local fake SMTP server (127.0.0.1, ephemeral port): TLS rules, headers, content, settings."""

import logging
import ssl
import time

import pytest
from fake_smtp_server import FakeSmtp, make_cert
from pydantic import SecretStr

from backend.accounts.mailer import ConsoleMailer, SmtpMailer, build_mailer, deliver
from backend.core.settings import Settings, SettingsError

BASE = "https://metis.example.test"
TOKEN = "tok_AbC-123_xyz"
PASSWORD = "s3cret-relay-password"


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    c = make_cert(tmp_path_factory.mktemp("cert"))
    if c is None:
        pytest.skip("openssl is not available to make a test certificate")
    return c


def trusting(cert):
    return ssl.create_default_context(cafile=str(cert[0]))


def mailer(port, **kw):
    kw.setdefault("allow_plaintext", True)
    return SmtpMailer("127.0.0.1", port, "Metis <noreply@metis.example.test>", BASE, timeout=5, **kw)


# ------------------------------------------------------------------ delivery and content
def test_starttls_delivery_has_link_and_no_credentials_in_the_message(cert):
    with FakeSmtp(starttls=True, cert=cert) as srv:
        m = mailer(
            srv.port,
            security="starttls",
            username="relay-user",
            password=PASSWORD,
            ssl_context=trusting(cert),
        )
        m.send_verification("new@example.org", TOKEN)
        m.send_reset("new@example.org", TOKEN)
        m.send_already_registered("new@example.org")
        sess = srv.sessions[0]
        assert sess.credentials == [("relay-user", PASSWORD)] and sess.tls
        assert "AUTH" not in sess.plaintext_before_tls  # credentials only after TLS
        assert len(srv.messages) == 3
    verify, reset, exists = srv.messages
    assert verify.get_content_type() == "text/plain" and not verify.is_multipart()
    assert f"{BASE}/auth.html?verify={TOKEN}" in verify.get_content()
    assert f"{BASE}/auth.html?reset={TOKEN}" in reset.get_content()
    assert TOKEN not in exists.get_content()
    for msg in srv.messages:
        text = msg.as_string()
        assert PASSWORD not in text and "relay-user" not in text
        assert "<html" not in text.lower() and "<a " not in text.lower()
        assert msg["To"] == "new@example.org" and msg["From"] == "Metis <noreply@metis.example.test>"
    assert srv.envelopes[0] == ("noreply@metis.example.test", ["new@example.org"])


def test_implicit_tls_delivery(cert):
    with FakeSmtp(implicit_tls=True, cert=cert) as srv:
        mailer(srv.port, security="tls", ssl_context=trusting(cert)).send_verification("a@example.org", TOKEN)
        assert srv.sessions[0].tls and len(srv.messages) == 1


# ------------------------------------------------------------------ TLS refusal
def test_starttls_not_offered_means_nothing_is_sent(cert):
    with FakeSmtp(starttls=False) as srv:
        m = mailer(srv.port, security="starttls", username="u", password=PASSWORD)
        with pytest.raises(Exception):  # noqa: B017 - any failure is acceptable; nothing may be transmitted
            m.send_verification("a@example.org", TOKEN)
        sess = srv.sessions[0]
        assert not sess.messages and not sess.credentials
        assert not any(c.startswith(("MAIL", "RCPT", "DATA")) for c in sess.commands)


def test_untrusted_certificate_is_rejected_by_default(cert):
    with FakeSmtp(starttls=True, cert=cert) as srv:
        m = mailer(srv.port, security="starttls", username="u", password=PASSWORD)  # default trust store
        with pytest.raises(ssl.SSLError):
            m.send_verification("a@example.org", TOKEN)
        assert not srv.sessions[0].credentials and not srv.sessions[0].messages
    with FakeSmtp(implicit_tls=True, cert=cert) as srv:
        with pytest.raises(ssl.SSLError):
            mailer(srv.port, security="tls").send_verification("a@example.org", TOKEN)
        assert not any(s.messages for s in srv.sessions)


def test_certificate_for_another_host_name_is_rejected(tmp_path):
    other = make_cert(tmp_path, san="DNS:other.example.test")
    if other is None:
        pytest.skip("openssl is not available to make a test certificate")
    with FakeSmtp(implicit_tls=True, cert=other) as srv:
        m = mailer(
            srv.port, security="tls", ssl_context=trusting(other)
        )  # trusted, but not valid for 127.0.0.1
        with pytest.raises(ssl.SSLCertVerificationError):
            m.send_verification("a@example.org", TOKEN)
        assert not any(s.messages for s in srv.sessions)


def test_plaintext_and_insecure_urls_are_refused_unless_explicitly_allowed():
    with pytest.raises(ValueError, match="plaintext"):
        SmtpMailer("h", 25, "a@b.test", BASE, security="none")
    with pytest.raises(ValueError, match="https"):
        SmtpMailer("h", 587, "a@b.test", "http://metis.test")
    with pytest.raises(ValueError, match="credentials"):
        SmtpMailer(
            "h", 25, "a@b.test", BASE, security="none", username="u", password="p", allow_plaintext=True
        )
    with pytest.raises(ValueError):
        SmtpMailer("h", 587, "a@b.test", BASE, username="u")  # username without password
    with pytest.raises(ValueError):
        SmtpMailer("h", 587, "a@b.test\r\nBcc: x@y.test", BASE)


def test_timeout_is_applied(cert):
    import socket

    with socket.socket() as silent:  # accepts connections (backlog) and never answers
        silent.bind(("127.0.0.1", 0))
        silent.listen(1)
        m = SmtpMailer("127.0.0.1", silent.getsockname()[1], "a@b.test", BASE, security="none", timeout=1,
                       allow_plaintext=True)  # fmt: skip
        t0 = time.monotonic()
        with pytest.raises(OSError):
            m.send_verification("a@example.org", TOKEN)
        assert time.monotonic() - t0 < 5


# ------------------------------------------------------------------ header injection
@pytest.mark.parametrize(
    "to",
    [
        "a@example.org\r\nBcc: evil@example.org",
        "a@example.org\nBcc: evil@example.org",
        "a@example.org\rX: y",
        "a@example.org,evil@example.org",
        "Name <a@example.org>",
        "a@example.org\0",
        "a b@example.org",
    ],
)
def test_injection_in_the_recipient_is_rejected_and_nothing_is_sent(to):
    with FakeSmtp() as srv:
        m = mailer(srv.port, security="none")
        for send in (m.send_verification, m.send_reset):
            with pytest.raises(ValueError):
                send(to, TOKEN)
        with pytest.raises(ValueError):
            m.send_already_registered(to)
        assert not srv.sessions or not any(s.messages for s in srv.sessions)


def test_injection_in_from_is_rejected_at_construction():
    for bad in ("a@b.test\nBcc: x@y.test", "a@b.test\rX: 1", "a@b.test\r\n"):
        with pytest.raises(ValueError):
            SmtpMailer("h", 587, bad, BASE)


def test_a_hostile_token_cannot_add_headers_or_break_the_link():
    m = mailer(1, security="none")
    msg = m.build_verification("a@example.org", "x\r\nBcc: evil@example.org")
    assert msg["Bcc"] is None and "\r\nBcc:" not in msg.as_string()
    assert "%0D%0A" in msg.get_content()


# ------------------------------------------------------------------ errors never leak through deliver()
def test_deliver_logs_class_name_only_and_never_raises(cert, caplog):
    with FakeSmtp(reject_rcpt=True) as srv:
        m = mailer(srv.port, security="none")
        m.instant = True  # run inline so the test can read the log
        with caplog.at_level(logging.DEBUG, logger="metis.accounts.mail"):
            deliver(m, "send_verification", "victim@example.org", TOKEN)
    text = caplog.text
    assert "SMTPRecipientsRefused" in text
    assert "victim@example.org" not in text and TOKEN not in text and "no such user" not in text


def test_repr_hides_the_password():
    m = mailer(1, security="starttls", username="u", password=PASSWORD)
    assert PASSWORD not in repr(m) and PASSWORD not in str(vars(m).get("_sender"))


# ------------------------------------------------------------------ settings and selection
def prod(**kw):
    base = {
        "env": "production",
        "database_url": "postgresql+psycopg://metis_app_login:Zq8vK2pLm9@db/metis",
        "secret_key": SecretStr("Zq8vK2pLm9xR4tWn7bYc1dFg5hJk3sAe6uIo0PlMnBvCxQwErTyUiOpAsDfGhJkL"),
        "redis_url": "redis://r:6379/0",
        "object_store_endpoint": "http://minio:9000",
        "object_store_access_key": "bucket-key-zq8v",
        "object_store_secret_key": "bucket-secret-k2pl",
    }
    base.update(kw)
    return Settings(**base)


GOOD = {
    "mail_backend": "smtp",
    "public_base_url": "https://metis.example.test",
    "smtp_host": "smtp.relay.test",
    "smtp_from": "noreply@metis.example.test",
}


def test_production_accepts_a_complete_smtp_configuration():
    s = prod(**GOOD, smtp_username="u", smtp_password=SecretStr("p"))
    assert isinstance(build_mailer(s), SmtpMailer)


@pytest.mark.parametrize(
    ("override", "needle"),
    [
        ({"mail_backend": None}, "METIS_MAIL_BACKEND"),
        ({"mail_backend": "console"}, "console"),
        ({"smtp_security": "none"}, "plaintext"),
        ({"public_base_url": "http://metis.example.test"}, "https"),
        ({"public_base_url": None}, "METIS_PUBLIC_BASE_URL"),
        ({"smtp_host": None}, "METIS_SMTP_HOST"),
        ({"smtp_from": None}, "METIS_SMTP_FROM"),
        ({"smtp_username": "u"}, "together"),
    ],
)
def test_production_refuses_unsafe_mail_settings(override, needle):
    with pytest.raises(SettingsError, match=needle):
        build_mailer(prod(**{**GOOD, **override}))


def test_blank_backend_from_compose_counts_as_unset(monkeypatch):
    monkeypatch.setenv("METIS_MAIL_BACKEND", "")
    assert Settings().mail_backend is None


def test_development_defaults_to_console_and_never_needs_mail_settings():
    assert isinstance(build_mailer(Settings(env="development")), ConsoleMailer)
    assert isinstance(build_mailer(Settings(env="test", mail_backend="console")), ConsoleMailer)


def test_plaintext_is_refused_in_production_even_if_settings_are_mutated():
    s = prod(**GOOD)
    s.smtp_security = "none"
    with pytest.raises(SettingsError, match="plaintext"):
        build_mailer(s)


def test_app_refuses_to_build_in_production_with_console(monkeypatch):
    from backend.core import settings as core
    from backend.main import create_app

    for k, v in {
        "METIS_ENV": "production",
        "METIS_DATABASE_URL": "postgresql+psycopg://metis_app_login:Zq8vK2pLm9@db/metis",
        "METIS_SECRET_KEY": "Zq8vK2pLm9xR4tWn7bYc1dFg5hJk3sAe6uIo0PlMnBvCxQwErTyUiOpAsDfGhJkL",
        "METIS_REDIS_URL": "redis://r:6379/0",
        "METIS_OBJECT_STORE_ENDPOINT": "http://minio:9000",
        "METIS_OBJECT_STORE_ACCESS_KEY": "bucket-key-zq8v",
        "METIS_OBJECT_STORE_SECRET_KEY": "bucket-secret-k2pl",
        "METIS_MAIL_BACKEND": "console",
    }.items():
        monkeypatch.setenv(k, v)
    core.get_settings.cache_clear()
    try:
        with pytest.raises(SettingsError, match="console"):
            create_app()
        monkeypatch.delenv("METIS_MAIL_BACKEND")
        core.get_settings.cache_clear()
        with pytest.raises(SettingsError, match="METIS_MAIL_BACKEND"):
            create_app()
    finally:
        monkeypatch.undo()
        core.get_settings.cache_clear()
