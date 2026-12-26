"""Mail delivery boundary: console, in-memory and SMTP (stdlib only)."""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote, urlsplit

log = logging.getLogger("metis.accounts.mail")


@runtime_checkable
class Mailer(Protocol):
    def send_verification(self, to: str, token: str) -> None: ...
    def send_already_registered(self, to: str) -> None: ...
    def send_reset(self, to: str, token: str) -> None: ...
    def send_contact(self, to: str, name: str, email: str, organization: str, subject: str, message: str) -> None: ...


# Delivery that must not be visible to the caller of /auth/forgot and /auth/resend-verification runs
# here, off the request path: a blocking real mailer would otherwise make the response time (and a
# mailer outage the status code) depend on whether the address has an account (F-131).
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="metis-mail")


def deliver(mailer: Any, method: str, *args: str) -> None:
    """Call `mailer.<method>(*args)` without letting it affect the request.

    A mailer that sets `instant = True` (console, in-memory) is called inline. Anything else is
    assumed to block (SMTP, an HTTP API) and is handed to a small worker pool. Errors are swallowed
    and logged by class name only (never the address or the token), so a mailer outage cannot be
    told apart from success by the caller.
    """
    send = getattr(mailer, method)

    def run() -> None:
        try:
            send(*args)
        except Exception as exc:  # noqa: BLE001 - class name only
            log.warning("mail delivery failed (%s)", type(exc).__name__)

    if getattr(mailer, "instant", False):
        run()
    else:
        _POOL.submit(run)


class ConsoleMailer:
    """Dev default: records that a mail would be sent. Never prints addresses or tokens."""

    instant = True

    def send_verification(self, to: str, token: str) -> None:
        log.info("verification mail queued (console mailer)")

    def send_already_registered(self, to: str) -> None:
        log.info("already-registered notice queued (console mailer)")

    def send_reset(self, to: str, token: str) -> None:
        log.info("password reset mail queued (console mailer)")

    def send_contact(self, to: str, name: str, email: str, organization: str, subject: str, message: str) -> None:
        log.info("contact mail queued (console mailer)")


class InMemoryMailer:
    """Test double: keeps an outbox so tests can read the token."""

    instant = True

    def __init__(self) -> None:
        self.outbox: list[tuple[str, str, str | None]] = []

    def send_verification(self, to: str, token: str) -> None:
        self.outbox.append(("verify", to, token))

    def send_already_registered(self, to: str) -> None:
        self.outbox.append(("exists", to, None))

    def send_reset(self, to: str, token: str) -> None:
        self.outbox.append(("reset", to, token))

    def send_contact(self, to: str, name: str, email: str, organization: str, subject: str, message: str) -> None:
        self.outbox.append(("contact", to, f"{name} <{email}> | {organization} | {subject} | {message}"))


# ---------------------------------------------------------------------------------------------- SMTP
_BARE_ADDRESS = re.compile(r"^[^\s<>(),;:\\\"@]+@[^\s<>(),;:\\\"@]+$")


def _header(value: str) -> str:
    """A header value, or ValueError. CR, LF and NUL are never allowed (header injection)."""
    if any(c in value for c in "\r\n\0"):
        raise ValueError("control character in header value")
    return value


def _recipient(to: str) -> str:
    """The recipient as one bare address: no display name, no list, no control characters."""
    _header(to)
    if not _BARE_ADDRESS.match(to) or len(to) > 254:
        raise ValueError("invalid recipient address")
    return to


class SmtpMailer:
    """Sends plain-text mail through any SMTP relay with the standard library (no vendor SDK).

    `security` is "starttls" (port 587 style) or "tls" (implicit TLS, port 465 style); both verify the server
    certificate and host name with the default trust store. Plaintext ("none") is refused unless
    `allow_plaintext=True`, which only tests and local development use. A server that does not offer STARTTLS
    makes the send fail before any credential or message is transmitted. Every socket operation has a timeout.
    The password is never logged or kept in a repr; `deliver()` logs class names only.
    Not `instant`: `deliver()` runs it on the worker pool.
    """

    instant = False

    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        base_url: str,
        *,
        security: str = "starttls",
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
        allow_plaintext: bool = False,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if security not in ("starttls", "tls", "none"):
            raise ValueError("security must be starttls, tls or none")
        if security == "none" and not allow_plaintext:
            raise ValueError("plaintext SMTP is not allowed")
        if security == "none" and username:
            raise ValueError("credentials are never sent over plaintext SMTP")
        if not host.strip():
            raise ValueError("SMTP host is missing")
        if bool(username) != bool(password):
            raise ValueError("SMTP username and password must be set together")
        _header(sender)
        bare = parseaddr(sender)[1]
        if not _BARE_ADDRESS.match(bare):
            raise ValueError("invalid From address")
        parts = urlsplit(base_url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("invalid public base URL")
        if parts.scheme != "https" and not allow_plaintext:
            raise ValueError("the public base URL must be https")
        self._host, self._port, self._security = host.strip(), port, security
        self._username, self._password = username, password
        self._sender, self._sender_bare = sender, bare
        self._base = base_url.rstrip("/")
        self._hostname = parts.hostname
        self._timeout = timeout
        self._ctx = ssl_context
        if security != "none" and ssl_context is None:
            self._ctx = ssl.create_default_context()  # certificate and host name verification on

    def __repr__(self) -> str:
        return f"SmtpMailer(host={self._host!r}, port={self._port}, security={self._security!r})"

    # -- messages (plain text only; the token appears only inside the link)
    def build_verification(self, to: str, token: str) -> EmailMessage:
        link = f"{self._base}/auth.html?verify={quote(token, safe='')}"
        body = (
            "Welcome to Metis.\n\nConfirm your email address and finish creating your account:\n\n"
            f"{link}\n\nThe link works once and expires. If you did not sign up, ignore this message.\n"
        )
        return self._message(to, "Confirm your Metis account", body)

    def build_already_registered(self, to: str) -> EmailMessage:
        link = f"{self._base}/auth.html"
        body = (
            "Someone tried to sign up to Metis with this address, which already has an account.\n\n"
            f"If it was you, sign in, or reset your password from the sign-in page:\n\n{link}\n\n"
            "If it was not you, no action is needed.\n"
        )
        return self._message(to, "Your Metis account", body)

    def build_reset(self, to: str, token: str) -> EmailMessage:
        link = f"{self._base}/auth.html?reset={quote(token, safe='')}"
        body = (
            f"A password reset was requested for your Metis account.\n\nChoose a new password:\n\n{link}\n\n"
            "The link works once and expires. If you did not ask for this, ignore this message.\n"
        )
        return self._message(to, "Reset your Metis password", body)

    def build_contact(self, to: str, name: str, email: str, organization: str, subject: str, message: str) -> EmailMessage:
        if not _BARE_ADDRESS.match(_header(email)):
            raise ValueError("invalid reply address")
        body = f"From: {_header(name)} <{email}>\nOrganization: {_header(organization) or '-'}\n\n{message}\n"
        msg = self._message(to, f"[Metis contact] {_header(subject)}", body)
        msg["Reply-To"] = email
        return msg

    def _message(self, to: str, subject: str, body: str) -> EmailMessage:
        msg = EmailMessage()
        msg["From"] = _header(self._sender)
        msg["To"] = _recipient(to)
        msg["Subject"] = _header(subject)
        msg.set_content(body)  # text/plain; no HTML part
        return msg

    # -- transport
    def _send(self, msg: EmailMessage) -> None:
        to = str(msg["To"])
        if self._security == "tls":
            client: smtplib.SMTP = smtplib.SMTP_SSL(
                self._host,
                self._port,
                timeout=self._timeout,
                context=self._ctx,
                local_hostname=self._hostname,
            )
        else:
            client = smtplib.SMTP(
                self._host, self._port, timeout=self._timeout, local_hostname=self._hostname
            )
        with client:
            if self._security == "starttls":
                client.ehlo()
                if not client.has_extn("starttls"):
                    raise smtplib.SMTPNotSupportedError("server does not offer STARTTLS")
                client.starttls(context=self._ctx)
                client.ehlo()
            if self._username and self._password:
                client.login(self._username, self._password)
            client.send_message(msg, from_addr=self._sender_bare, to_addrs=[to])

    def send_verification(self, to: str, token: str) -> None:
        self._send(self.build_verification(to, token))

    def send_already_registered(self, to: str) -> None:
        self._send(self.build_already_registered(to))

    def send_reset(self, to: str, token: str) -> None:
        self._send(self.build_reset(to, token))

    def send_contact(self, to: str, name: str, email: str, organization: str, subject: str, message: str) -> None:
        self._send(self.build_contact(to, name, email, organization, subject, message))


def build_mailer(settings: Any) -> Mailer:
    """The mailer METIS_MAIL_BACKEND selects. Unset means console, which `Settings` refuses in production."""
    problems = settings.mail_problems()
    if problems:
        from backend.core.settings import SettingsError

        raise SettingsError("refusing to start in production: " + "; ".join(problems))
    if settings.mail_backend != "smtp":
        return ConsoleMailer()
    password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
    plain = settings.env != "production"
    return SmtpMailer(
        settings.smtp_host or "",
        settings.smtp_port,
        settings.smtp_from or "",
        settings.public_base_url or "",
        security=settings.smtp_security,
        username=settings.smtp_username,
        password=password,
        timeout=settings.smtp_timeout_s,
        allow_plaintext=plain,
    )
