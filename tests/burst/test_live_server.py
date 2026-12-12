"""The shared test server (burst_support.LiveServer) keeps the port it chose, and gives it back when it stops or fails to start.
A port that is chosen and then released before uvicorn binds it again can be taken by another process in between (a concurrent
pytest run, an outgoing connection), which showed up as 'address already in use' / 'test server did not start'."""

import json
import socket
import urllib.request

import pytest
from burst_support import LiveServer
from fastapi import FastAPI


def _try_to_bind(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
    except OSError:
        return False
    finally:
        s.close()
    return True


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:  # noqa: S310 - a http://127.0.0.1 URL built by the test
        return r.status, json.loads(r.read())


def _app():
    app = FastAPI()
    app.get("/ping")(lambda: {"ok": True})
    return app


def test_nobody_else_can_take_the_port_from_the_moment_it_is_chosen_until_the_server_stops():
    srv = LiveServer(_app())
    assert not _try_to_bind(srv.port), "the port was free between choosing it and starting the server"
    with srv:
        assert _get(f"{srv.url}/ping") == (200, {"ok": True})
        assert not _try_to_bind(srv.port)
    # (not "can the number be bound again": after traffic Linux keeps it busy for a moment while connections close)
    assert srv.sock.fileno() == -1, "the socket was not closed when the server stopped"


def test_many_servers_at_once_get_different_working_ports():
    servers = [LiveServer(_app()) for _ in range(12)]
    assert len({s.port for s in servers}) == len(servers)
    for s in servers:
        s.__enter__()
    try:
        assert all(_get(f"{s.url}/ping")[0] == 200 for s in servers)
    finally:
        for s in servers:
            s.__exit__(None, None, None)
    assert all(s.sock.fileno() == -1 for s in servers)


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_server_that_fails_to_start_releases_its_port(tmp_path):
    srv = LiveServer(_app(), ssl=(str(tmp_path / "no-such.key"), str(tmp_path / "no-such.pem")))
    with pytest.raises(
        RuntimeError, match="did not start"
    ):  # (a failed __enter__ is never followed by __exit__)
        srv.__enter__()
    assert _try_to_bind(srv.port), "the port was still held after the server failed to start"
    assert not srv.thread.is_alive()


def test_stopping_a_server_that_was_never_started_releases_its_port():
    srv = LiveServer(_app())
    srv.__exit__(None, None, None)
    assert _try_to_bind(srv.port)
