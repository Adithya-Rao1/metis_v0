"""POST /contact: delivery, validation, honeypot, rate limit, header-injection safety."""

import pytest

from backend.accounts.mailer import SmtpMailer
from backend.contact import router as contact_router

GOOD = {"name": "Ada Lovelace", "email": "ada@example.org", "organization": "Analytical Engines", "subject": "Pilot", "message": "We would like to try Metis."}


@pytest.fixture
def app(app):
    app.include_router(contact_router)
    return app


def test_message_is_mailed_to_the_configured_address(client):
    r = client.post("/contact", GOOD)
    assert r.status_code == 202
    kind, to, body = client.mailer.outbox[-1]
    assert kind == "contact" and to == "adithya@metis-bio.com"
    assert "ada@example.org" in body and "We would like to try Metis." in body


def test_requires_csrf(client):
    assert client.post("/contact", GOOD, csrf=False).status_code == 403


@pytest.mark.parametrize("field,value", [("name", ""), ("email", "not-an-email"), ("subject", "a\nBcc: x@y.z"), ("message", ""), ("email", "a@b.co\r\nBcc: x@y.z")])
def test_invalid_input_is_rejected(client, field, value):
    assert client.post("/contact", {**GOOD, field: value}).status_code == 422
    assert not client.mailer.outbox


def test_honeypot_is_accepted_but_nothing_is_sent(client):
    assert client.post("/contact", {**GOOD, "website": "http://spam.example"}).status_code == 202
    assert not client.mailer.outbox


def test_rate_limited_per_ip(client):
    codes = [client.post("/contact", GOOD).status_code for _ in range(7)]
    assert codes[:5] == [202] * 5 and codes[5] == 429


def test_mail_failure_is_a_502_without_echoing_the_message(client):
    def boom(*a, **k):
        raise RuntimeError("smtp down")

    client.mailer.send_contact = boom
    r = client.post("/contact", GOOD)
    assert r.status_code == 502 and "Lovelace" not in r.text


def test_smtp_message_has_reply_to_and_single_line_headers():
    m = SmtpMailer("smtp.example.org", 587, "Metis <noreply@metis-bio.com>", "https://metis-bio.com")
    msg = m.build_contact("adithya@metis-bio.com", "Ada", "ada@example.org", "Org", "Pilot", "Hello")
    assert msg["Reply-To"] == "ada@example.org" and msg["Subject"] == "[Metis contact] Pilot"
    assert msg["To"] == "adithya@metis-bio.com"
    with pytest.raises(ValueError):
        m.build_contact("adithya@metis-bio.com", "Ada", "ada@example.org", "Org", "Hi\nBcc: x@y.z", "Hello")
