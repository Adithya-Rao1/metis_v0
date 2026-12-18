"""deploy/ops/healthcheck.py: probes, disk and backup thresholds, overdue MD folders, log scanning, redaction config, alerting."""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import shutil
import socketserver
import sys
import threading
import time
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("metis_healthcheck_mod", ROOT / "deploy/ops/healthcheck.py")
hc = importlib.util.module_from_spec(spec)
sys.modules["metis_healthcheck_mod"] = hc
spec.loader.exec_module(hc)

GIB = 1024**3


class Server:
    def __init__(self, status=200, body=b'{"status":"ok"}'):
        outer = self
        self.status, self.body, self.posts = status, body, []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(outer.status)
                self.end_headers()
                self.wfile.write(outer.body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                outer.posts.append(json.loads(self.rfile.read(n)))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


# ---------------------------------------------------------------------------------------------------------- probes
def test_probe_ok_on_ready_and_crit_on_503_wrong_body_or_unreachable(server):
    assert hc.check_probe(server.url + "/health/ready", tries=1).level == "ok"
    server.status = 503
    assert hc.check_probe(server.url, tries=1, delay=0).level == "crit"
    server.status, server.body = 200, b'{"status":"degraded"}'
    assert hc.check_probe(server.url, tries=1).level == "crit"
    r = hc.check_probe("http://127.0.0.1:1/health/ready", tries=2, delay=0)
    assert r.level == "crit" and "not ready after 2 tries" in r.detail


# ------------------------------------------------------------------------------------------------------------ disk
def fake_usage(monkeypatch, total_gib, used_gib):
    U = namedtuple("U", "total used free")
    monkeypatch.setattr(
        hc.shutil, "disk_usage", lambda _p: U(total_gib * GIB, used_gib * GIB, (total_gib - used_gib) * GIB)
    )


@pytest.mark.parametrize(
    ("total", "used", "level"),
    [
        (1000, 500, "ok"),
        (1000, 810, "warn"),
        (1000, 910, "crit"),
        (100, 95, "crit"),
        (30, 23, "warn"),
        (30, 27, "crit"),
        (200, 100, "ok"),
    ],
)
def test_disk_thresholds_include_room_for_the_4_gib_job_limit(monkeypatch, tmp_path, total, used, level):
    fake_usage(monkeypatch, total, used)
    assert hc.check_disk(tmp_path, 80, 90).level == level


def test_disk_unreadable_path_is_critical(tmp_path):
    assert hc.check_disk(tmp_path / "nope", 80, 90).level == "crit"


# ----------------------------------------------------------------------------------------------------- md overdue
def job(root: Path, owner: str, jid: str, state: str, age_days: float, now: float):
    d = root / owner / jid
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"id": jid, "state": state, "created": now - age_days * 86400}))


def test_overdue_md_jobs_warn_only_when_the_purge_is_clearly_not_running(tmp_path):
    now = time.time()
    o = "a" * 32
    job(tmp_path, o, "1" * 32, "done", 3, now)
    job(tmp_path, o, "2" * 32, "failed", 15, now)  # inside retention + grace
    job(tmp_path, o, "3" * 32, "running", 0.1, now)
    assert hc.check_md_overdue(tmp_path, now).level == "ok"
    job(tmp_path, o, "4" * 32, "done", 17, now)
    r = hc.check_md_overdue(tmp_path, now)
    assert r.level == "warn" and "1 finished" in r.detail
    job(tmp_path, "b" * 32, "5" * 32, "queued", 3, now)
    assert "1 stuck" in hc.check_md_overdue(tmp_path, now).detail
    assert hc.check_md_overdue(tmp_path / "missing", now).level == "ok"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_md_overdue_skips_job_folders_the_monitor_cannot_read(tmp_path):
    now = time.time()
    o = "a" * 32
    job(tmp_path, o, "1" * 32, "done", 3, now)
    job(tmp_path, o, "2" * 32, "done", 3, now)
    (tmp_path / o / ("2" * 32)).chmod(0o000)  # the app user's folders are 0700 and the monitor is another user
    try:
        r = hc.check_md_overdue(tmp_path, now)
    finally:
        (tmp_path / o / ("2" * 32)).chmod(0o700)
    assert r.level == "ok" and "1 not readable" in r.detail and "1 job folders checked" in r.detail


# ------------------------------------------------------------------------------------------------------- backup
def write_status(d: Path, ok: bool, hours_ago: float, **extra):
    t = time.gmtime(time.time() - hours_ago * 3600)
    (d / "last_backup.json").write_text(
        json.dumps({"ok": ok, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", t), **extra})
    )


def test_backup_freshness_and_failure(tmp_path):
    assert hc.check_backup(tmp_path, 36).level == "warn"  # never ran
    write_status(tmp_path, True, 2)
    assert hc.check_backup(tmp_path, 36).level == "ok"
    write_status(tmp_path, True, 50)
    assert hc.check_backup(tmp_path, 36).level == "crit"
    write_status(tmp_path, False, 1, error="BackupError: restore verification FAILED")
    r = hc.check_backup(tmp_path, 36)
    assert r.level == "crit" and "FAILED" in r.detail
    (tmp_path / "last_backup.json").write_text("{not json")
    assert hc.check_backup(tmp_path, 36).level == "crit"


# --------------------------------------------------------------------------------------------------------- logs
LEAKY = [
    "user alice@example.org logged in",
    "cookie metis_session=abcdef123456 set",
    "Authorization: Bearer abcdefghijklmnop",
    "jwt eyJhbGciOiJIUzUxMiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJl",
    "connect postgresql://metis_app_login:hunter2secret@postgres:5432/metis",
    'payload {"password": "correct horse battery"}',
    "smiles=CC(=O)Oc1ccccc1C(=O)O",
    "GET /auth/verify?token=0123456789abcdef0123456789abcdef HTTP/1.1",
    "InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3",
    "  1  0  0  0  0  0            999 V2000",
]
CLEAN = [
    '{"level": "INFO", "msg": "maintenance done: rate_limit_buckets=1 session_revocations=0"}',
    "password=[REDACTED]",
    "Bearer [REDACTED]",
    "uvicorn started on 0.0.0.0:8000",
]


@pytest.mark.parametrize("line", LEAKY)
def test_scan_flags_each_kind_of_leak_without_echoing_it(line):
    hits = hc.scan_text("ok\n" + line + "\nok")
    assert hits and hits[0][0] == 2 and all(isinstance(n, str) for _, n in hits)
    assert all(line not in name for _, name in hits)


@pytest.mark.parametrize("line", CLEAN)
def test_scan_passes_clean_lines(line):
    assert hc.scan_text(line) == []


def test_output_of_the_real_redaction_pipeline_passes_the_scan_and_raw_output_does_not():
    from backend.core.logging import configure_logging

    buf = io.StringIO()
    configure_logging("DEBUG", stream=buf)
    log = logging.getLogger("scan-test")
    try:
        log.info("login alice@example.org password=%s smiles=%s", "hunter2hunter2", "CC(=O)Oc1ccccc1C(=O)O")
        log.info("request", extra={"token": "abcdef0123456789", "email": "bob@example.org"})
    finally:
        for h in list(logging.getLogger().handlers):
            if getattr(h, "_metis", False):
                logging.getLogger().removeHandler(h)
    out = buf.getvalue()
    assert "alice@" not in out and out.strip()
    assert hc.scan_text(out) == []
    assert hc.scan_text(
        "login alice@example.org password=hunter2hunter2"
    )  # the same text, unredacted, is caught


def test_scan_logs_command_exit_codes(tmp_path):
    f = tmp_path / "log.txt"
    f.write_text("fine\n")
    assert hc.main(["scan-logs", str(f)]) == 0
    f.write_text("leak bob@example.org\n")
    assert hc.main(["scan-logs", str(f)]) == 1


def test_the_shipped_uvicorn_log_config_passes_and_a_weakened_one_fails(tmp_path):
    shipped = ROOT / "deploy/uvicorn_log_config.json"
    assert hc.check_log_config(shipped).level == "ok"
    cfg = json.loads(shipped.read_text())
    cfg["handlers"]["default"]["filters"] = []
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg))
    assert "no redaction filter" in hc.check_log_config(p).detail
    cfg = json.loads(shipped.read_text())
    cfg["loggers"]["uvicorn.access"]["level"] = "INFO"
    cfg["loggers"]["uvicorn"]["propagate"] = True
    p.write_text(json.dumps(cfg))
    d = hc.check_log_config(p).detail
    assert "query strings" in d and "propagates" in d
    assert hc.check_log_config(tmp_path / "missing.json").level == "crit"


# ---------------------------------------------------------------------------------------------------- alerting
def test_notifier_alerts_on_change_reminds_later_and_announces_recovery():
    sent, clock = [], [1000.0]
    n = hc.Notifier(send=lambda subj, text: sent.append(subj), now=lambda: clock[0])
    ok, bad = hc.Result("probe", "ok", "ready"), hc.Result("probe", "crit", "down")
    assert n.update([ok]) == [] and sent == []
    assert n.update([bad]) == ["probe"] and sent == ["[metis] CRIT: probe"]
    clock[0] += 60
    assert n.update([bad]) == []  # no spam every minute
    clock[0] += hc.REMIND_EVERY_S
    assert n.update([bad]) == ["probe"]  # reminder
    assert n.update([ok]) == ["probe"] and sent[-1] == "[metis] RECOVERED: probe"
    assert n.update([ok]) == []


def test_webhook_alert_posts_json_and_refuses_plain_http_by_default(server, monkeypatch):
    env = {"METIS_ALERT_WEBHOOK_URL": server.url + "/hook"}
    assert hc.send_alert("[metis] CRIT: probe", "down", env) == 0  # http refused
    assert server.posts == []
    assert hc.send_alert("[metis] CRIT: probe", "down", {**env, "METIS_ALERT_ALLOW_HTTP": "1"}) == 1
    assert "CRIT: probe" in server.posts[0]["text"] and server.posts[0]["content"] == server.posts[0]["text"]


def test_alert_command_exits_non_zero_when_no_channel_is_configured(monkeypatch):
    for k in ("METIS_ALERT_WEBHOOK_URL", "METIS_ALERT_SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    assert hc.main(["alert", "--message", "maintenance failed"]) == 1


class _SMTP(socketserver.StreamRequestHandler):
    def handle(self):
        w = lambda s: self.wfile.write((s + "\r\n").encode())  # noqa: E731
        w("220 test")
        data = False
        for raw in self.rfile:
            line = raw.decode().rstrip()
            if data:
                if line == ".":
                    data = False
                    w("250 queued")
                else:
                    self.server.mail.append(line)
                continue
            cmd = line.split(" ")[0].upper()
            if cmd == "EHLO":
                w("250 test")
            elif cmd in ("MAIL", "RCPT"):
                w("250 ok")
            elif cmd == "DATA":
                data = True
                w("354 go")
            elif cmd == "QUIT":
                w("221 bye")
                return
            else:
                w("250 ok")


def test_smtp_alert_reaches_a_relay():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SMTP)
    srv.mail = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env = {
        "METIS_ALERT_SMTP_HOST": "127.0.0.1",
        "METIS_ALERT_SMTP_PORT": str(srv.server_address[1]),
        "METIS_ALERT_SMTP_SECURITY": "none",
        "METIS_ALERT_FROM": "metis@example.org",
        "METIS_ALERT_TO": "owner@example.org",
    }
    try:
        assert hc.send_alert("[metis] WARN: disk", "90% used", env) == 1
    finally:
        srv.shutdown()
        srv.server_close()
    body = "\n".join(srv.mail)
    assert "Subject: [metis] WARN: disk" in body and "90% used" in body


def test_check_exit_codes_and_loop_validation(monkeypatch, tmp_path, server):
    for k in ("METIS_ALERT_WEBHOOK_URL", "METIS_ALERT_SMTP_HOST", "METIS_PROBE_EXTERNAL_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("METIS_PROBE_URL", server.url)
    monkeypatch.setenv("METIS_MD_ROOT", str(tmp_path))
    monkeypatch.delenv("METIS_BACKUP_DIR", raising=False)
    from backend.maintenance import runner

    runner._record_status(True, {}, [])  # a recent, successful maintenance run (a missing one is a warning)
    fake_usage(monkeypatch, 1000, 100)
    assert hc.main(["check"]) == 0
    fake_usage(monkeypatch, 1000, 850)
    assert hc.main(["check"]) == 2  # warning only
    server.status = 503
    monkeypatch.setattr(hc.time, "sleep", lambda _s: None)
    assert hc.main(["check"]) == 1
    with pytest.raises(SystemExit):
        hc.main(["check", "--loop", "1"])
    shutil.rmtree(tmp_path, ignore_errors=True)
