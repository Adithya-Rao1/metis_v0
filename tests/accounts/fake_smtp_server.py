"""A minimal SMTP server for tests: stdlib only, 127.0.0.1, ephemeral port. Never leaves the machine."""

from __future__ import annotations

import base64
import shutil
import socketserver
import ssl
import subprocess
import threading
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path


@dataclass
class Session:
    commands: list[str] = field(default_factory=list)  # as received, in order (AUTH payloads redacted)
    tls: bool = False
    credentials: list[tuple[str, str]] = field(default_factory=list)
    messages: list[tuple[str, list[str], bytes]] = field(default_factory=list)
    plaintext_before_tls: list[str] = field(default_factory=list)


class FakeSmtp:
    def __init__(
        self,
        *,
        starttls: bool = False,
        implicit_tls: bool = False,
        cert: tuple[Path, Path] | None = None,
        require_auth: bool = False,
        reject_rcpt: bool = False,
    ) -> None:
        self.sessions: list[Session] = []
        self._lock = threading.Lock()
        outer = self
        ctx = None
        if cert:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert[0]), str(cert[1]))

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                sess = Session()
                with outer._lock:
                    outer.sessions.append(sess)
                conn = self.request
                if implicit_tls and ctx:
                    try:
                        conn = ctx.wrap_socket(conn, server_side=True)
                    except (ssl.SSLError, OSError):
                        return
                    sess.tls = True
                rf, wf = conn.makefile("rb"), conn.makefile("wb")

                def say(line: str) -> None:
                    wf.write(line.encode() + b"\r\n")
                    wf.flush()

                say("220 fake ESMTP")
                sender, rcpts = "", []
                authed = False
                try:
                    while True:
                        raw = rf.readline()
                        if not raw:
                            return
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        verb = line.split(" ", 1)[0].upper()
                        sess.commands.append(verb if verb == "AUTH" else line)
                        if not sess.tls:
                            sess.plaintext_before_tls.append(verb if verb == "AUTH" else line)
                        if verb in ("EHLO", "HELO"):
                            caps = ["250-fake", "250-8BITMIME"]
                            if starttls and ctx and not sess.tls:
                                caps.append("250-STARTTLS")
                            caps.append("250 AUTH PLAIN LOGIN")
                            for c in caps:
                                say(c)
                        elif verb == "STARTTLS":
                            say("220 go ahead")
                            try:
                                conn = ctx.wrap_socket(conn, server_side=True)  # type: ignore[union-attr]
                            except (ssl.SSLError, OSError):
                                return
                            sess.tls = True
                            rf, wf = conn.makefile("rb"), conn.makefile("wb")
                        elif verb == "AUTH":
                            parts = line.split()
                            if parts[1].upper() == "PLAIN" and len(parts) > 2:
                                _, user, pw = base64.b64decode(parts[2]).decode().split("\0")
                            else:
                                say("334 VXNlcm5hbWU6")
                                user = base64.b64decode(rf.readline().strip()).decode()
                                say("334 UGFzc3dvcmQ6")
                                pw = base64.b64decode(rf.readline().strip()).decode()
                            sess.credentials.append((user, pw))
                            authed = True
                            say("235 ok")
                        elif verb == "MAIL":
                            if require_auth and not authed:
                                say("530 auth required")
                                continue
                            sender = line.split(":", 1)[1].strip().strip("<>").split(">")[0]
                            say("250 ok")
                        elif verb == "RCPT":
                            if reject_rcpt:
                                say("550 no such user")
                                continue
                            rcpts.append(line.split(":", 1)[1].strip().strip("<>"))
                            say("250 ok")
                        elif verb == "DATA":
                            say("354 end with .")
                            buf = []
                            while True:
                                chunk = rf.readline()
                                if chunk in (b".\r\n", b""):
                                    break
                                buf.append(chunk[1:] if chunk.startswith(b"..") else chunk)
                            sess.messages.append((sender, list(rcpts), b"".join(buf)))
                            rcpts = []
                            say("250 queued")
                        elif verb == "QUIT":
                            say("221 bye")
                            return
                        else:
                            say("250 ok")
                except (OSError, ssl.SSLError):
                    return

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._srv = Server(("127.0.0.1", 0), Handler)
        self.port: int = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> FakeSmtp:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    @property
    def messages(self) -> list[EmailMessage]:
        return [
            message_from_bytes(raw, policy=policy.default) for s in self.sessions for _, _, raw in s.messages
        ]

    @property
    def envelopes(self) -> list[tuple[str, list[str]]]:
        return [(f, t) for s in self.sessions for f, t, _ in s.messages]


def make_cert(directory: Path, san: str = "IP:127.0.0.1,DNS:localhost") -> tuple[Path, Path] | None:
    """A throwaway self-signed certificate for 127.0.0.1 through the openssl CLI, or None when it is missing."""
    openssl = shutil.which("openssl")
    if openssl is None:
        return None
    crt, key = directory / "c.pem", directory / "k.pem"
    try:
        subprocess.run(  # noqa: S603 - fixed argv, test-only temp paths
            [
                openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                "-keyout", str(key), "-out", str(crt), "-subj", "/CN=127.0.0.1",
                "-addext", f"subjectAltName={san}",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return crt, key
