"""Registration mail is delivered off the request path for every branch (no allowlist timing side channel)."""

import logging
import statistics
import threading
import time

from backend.accounts.config import AccountsConfig

PW = "correct horse battery"
TERMS = "2026-01"
DELAY = 0.5
N = 12


class SlowMailer:
    """Blocks like a real relay would (not `instant`, so deliver() hands it to the worker pool)."""

    instant = False

    def __init__(self, delay=DELAY, fail=False):
        self.delay, self.fail = delay, fail
        self.sent: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def _do(self, kind, to):
        time.sleep(self.delay)
        if self.fail:
            raise ConnectionRefusedError(f"relay down for {to}")  # message must never reach a log
        with self._lock:
            self.sent.append((kind, to))

    def send_verification(self, to, token):
        self._do("verify", to)

    def send_already_registered(self, to):
        self._do("exists", to)

    def send_reset(self, to, token):
        self._do("reset", to)

    def wait_for(self, n, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                if len(self.sent) >= n:
                    return True
            time.sleep(0.02)
        return False


def invite_app(app, mailer, allowed):
    app.state.accounts_config = AccountsConfig(
        bcrypt_cost=4,
        terms_version=TERMS,
        cookie_secure=True,
        signup_mode="allowlist",
        invite_allowlist=" ".join(allowed),
        rl_register_ip=(100000, 3600),
        rl_register_email=(100000, 3600),
    )
    app.state.mailer = mailer
    return app


def reg(client, email):
    t0 = time.perf_counter()
    r = client.register(email, PW)
    return time.perf_counter() - t0, r


def test_allowed_and_not_allowed_registrations_take_the_same_time(app, client):
    allowed = [f"yes{i}@example.test" for i in range(N)]
    mailer = invite_app(app, SlowMailer(), allowed).state.mailer
    client.csrf()
    reg(client, "warm@example.test")  # warm up bcrypt, the pool and connections
    fast, slow, bodies = [], [], set()
    for i in range(N):  # interleaved so that drift on a busy machine hits both groups alike
        for email, bucket in ((f"yes{i}@example.test", slow), (f"no{i}@example.test", fast)):
            dt, r = reg(client, email)
            assert r.status_code == 202
            bodies.add(r.text)
            bucket.append(dt)
    assert len(bodies) == 1  # identical body
    m_allowed, m_denied = statistics.median(slow), statistics.median(fast)
    # A leak would add DELAY (0.5 s). Allow a generous 0.2 s for noise: the signal is 2.5x the tolerance.
    assert abs(m_allowed - m_denied) < 0.2, (m_allowed, m_denied)
    assert m_allowed < DELAY * 0.6  # the response never waited for the mailer
    assert mailer.wait_for(N)  # and the mail still went out afterwards, for the allowed addresses only
    assert {to for _, to in mailer.sent} == set(allowed)


def test_already_registered_branches_do_not_wait_for_the_mailer_either(app, client):
    mailer = invite_app(app, SlowMailer(), ["acct@example.test"]).state.mailer
    client.csrf()
    assert reg(client, "acct@example.test")[1].status_code == 202  # unverified account exists
    assert mailer.wait_for(1)
    times = [
        reg(client, "acct@example.test") for _ in range(5)
    ]  # repeat registration of an unverified address
    assert all(r.status_code == 202 for _, r in times)
    assert statistics.median(t for t, _ in times) < DELAY * 0.6
    # verified account: the "already registered" notice branch
    mailer.sent.clear()
    # verify through the DB token is impossible with a slow mailer (no outbox), so use an in-memory mailer for that step
    from backend.accounts.mailer import InMemoryMailer

    app.state.mailer = InMemoryMailer()
    client.mailer = app.state.mailer
    assert reg(client, "acct@example.test")[1].status_code == 202
    assert client.verify("acct@example.test").status_code == 200
    app.state.mailer = SlowMailer()
    notices = [reg(client, "acct@example.test") for _ in range(5)]
    assert all(r.status_code == 202 for _, r in notices)
    assert statistics.median(t for t, _ in notices) < DELAY * 0.6
    assert app.state.mailer.wait_for(5) and {k for k, _ in app.state.mailer.sent} == {"exists"}


def test_a_failing_mailer_never_changes_the_response_and_logs_the_class_only(app, client, caplog):
    invite_app(app, SlowMailer(delay=0.0, fail=True), ["ok@example.test"])
    client.csrf()
    with caplog.at_level(logging.DEBUG, logger="metis.accounts.mail"):
        good = client.register("ok@example.test", PW)
        again = client.register("ok@example.test", PW)
        denied = client.register("nope@example.test", PW)
        forgot = client.post("/auth/forgot", {"email": "ok@example.test"})
        time.sleep(0.5)  # let the pool run the failing sends
    assert (good.status_code, again.status_code, denied.status_code) == (202, 202, 202)
    assert good.json() == again.json() == denied.json() and forgot.status_code == 202
    assert "ConnectionRefusedError" in caplog.text
    assert "relay down" not in caplog.text and "example.test" not in caplog.text


def test_instant_mailers_still_deliver_inline(app, client):
    """The in-memory mailer used by the rest of the suite keeps its synchronous behaviour."""
    client.csrf()
    assert client.register("inline@example.test", PW).status_code == 202
    assert client.token_for("inline@example.test")
