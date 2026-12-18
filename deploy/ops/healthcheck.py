#!/usr/bin/env python3
# ruff: noqa: E501
"""Small standard-library monitor for the Metis preview: no third-party service, no extra packages.

    healthcheck.py check [--loop SECONDS]      run every check; with --loop keep running and alert on state changes
    healthcheck.py alert --message TEXT        send one alert through the configured channel(s) (used by run-maintenance.sh)
    healthcheck.py scan-logs [FILE]            read log text (FILE or stdin) and fail if it contains personal data or secrets
    healthcheck.py log-config [FILE]           static check that every uvicorn logger goes through the redaction filter

Checks (each yields ok / warn / crit):
  probe       GET METIS_PROBE_URL (default http://app:8000/health/ready) must answer 200 {"status":"ok"}; optionally also
              METIS_PROBE_EXTERNAL_URL (the public https URL: proves DNS, TLS and the proxy) and the certificate's days left.
  disk        used percent of the filesystem holding METIS_MD_ROOT (warn/crit thresholds) and free space for at least two
              4 GiB MD jobs (limits.MAX_JOB_BYTES).
  md_overdue  finished MD job folders older than the retention period (14 days) plus 2 days of grace: the maintenance
              runner is not purging (it logs failures but a loop-mode container keeps running, so exit codes cannot show it).
  backup      last_backup.json written by metis_backup.py: ok flag and age (default 36 h).

Alert channels (all optional; with none, results go to stderr/exit code only):
  METIS_ALERT_WEBHOOK_URL   POST {"text": "...", "content": "..."} (Slack/Mattermost/Discord-compatible; https unless METIS_ALERT_ALLOW_HTTP=1)
  METIS_ALERT_SMTP_HOST/PORT/USER/PASSWORD + METIS_ALERT_FROM + METIS_ALERT_TO   mail through any SMTP relay (STARTTLS by default, TLS on 465; METIS_ALERT_SMTP_SECURITY=starttls|ssl|none)
Exit codes of `check` (without --loop): 0 all ok, 1 at least one crit, 2 only warnings. Messages never contain row data.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import re
import shutil
import smtplib
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path

GIB = 1024**3
JOB_LIMIT_BYTES = 4 * GIB  # backend/mdprep/limits.py MAX_JOB_BYTES
RETENTION_DAYS = 14  # backend/mdprep/limits.py RETENTION_DAYS
OVERDUE_GRACE_DAYS = 2
STALE_AFTER_S = 6 * 3600  # backend/mdprep/limits.py STALE_AFTER_S
REMIND_EVERY_S = 6 * 3600
HEX32 = re.compile(r"^[0-9a-f]{32}$")
LEVELS = {"ok": 0, "warn": 1, "crit": 2}


@dataclasses.dataclass
class Result:
    name: str
    level: str
    detail: str


def log(msg: str) -> None:
    print(
        f"{dt.datetime.now(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')} monitor: {msg}",
        file=sys.stderr,
        flush=True,
    )


# ------------------------------------------------------------------------------------------------------------- probes
def http_get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "metis-healthcheck"})  # noqa: S310 - owner-configured URL
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read(4096)
    except urllib.error.HTTPError as e:
        return e.code, b""


def check_probe(url: str, tries: int = 3, delay: float = 2.0, label: str = "probe") -> Result:
    last = "no attempt"
    for i in range(tries):
        try:
            status, body = http_get(url)
            if status == 200 and json.loads(body or b"{}").get("status") == "ok":
                return Result(label, "ok", "ready")
            last = f"HTTP {status}"
        except (OSError, ValueError, urllib.error.URLError) as exc:
            last = type(exc).__name__
        if i + 1 < tries:
            time.sleep(delay)
    return Result(label, "crit", f"{url.split('?')[0]} not ready after {tries} tries ({last})")


def cert_days_left(host: str, port: int = 443, timeout: float = 5.0) -> float:
    ctx = ssl.create_default_context()
    with (
        socket.create_connection((host, port), timeout=timeout) as raw,
        ctx.wrap_socket(raw, server_hostname=host) as s,
    ):
        cert = s.getpeercert()
    not_after = ssl.cert_time_to_seconds(cert["notAfter"])
    return (not_after - time.time()) / 86400


def check_certificate(url: str) -> Result | None:
    m = re.match(r"^https://([^/:]+)(?::(\d+))?/", url)
    if not m:
        return None
    try:
        days = cert_days_left(m[1], int(m[2] or 443))
    except (OSError, ssl.SSLError, ValueError, KeyError) as exc:
        return Result("certificate", "crit", f"TLS check of {m[1]} failed ({type(exc).__name__})")
    level = "crit" if days < 5 else "warn" if days < 14 else "ok"
    return Result("certificate", level, f"{days:.0f} days left")


# --------------------------------------------------------------------------------------------------------------- disk
def check_disk(root: Path, warn_pct: float, crit_pct: float) -> Result:
    try:
        usage = shutil.disk_usage(root)
    except OSError as exc:
        return Result("disk", "crit", f"cannot stat {root} ({type(exc).__name__})")
    pct = 100 * usage.used / usage.total if usage.total else 100.0
    free_gib = usage.free / GIB
    detail = f"{pct:.0f}% used, {free_gib:.1f} GiB free"
    if pct >= crit_pct or usage.free < JOB_LIMIT_BYTES:
        return Result(
            "disk", "crit", detail + " (less than one 4 GiB MD job fits, or over the critical threshold)"
        )
    if pct >= warn_pct or usage.free < 2 * JOB_LIMIT_BYTES:
        return Result(
            "disk", "warn", detail + " (fewer than two 4 GiB MD jobs fit, or over the warning threshold)"
        )
    return Result("disk", "ok", detail)


def check_md_overdue(root: Path, now: float | None = None) -> Result:
    """Job folders are private to the app user (0700/0600) and the monitor runs as another user, so most or all of them
    can be unreadable here. Those are counted and skipped: the maintenance check covers the purge itself."""
    now = time.time() if now is None else now
    if not root.is_dir():
        return Result("md_overdue", "ok", "no MD root")
    overdue = stale = total = unreadable = 0
    limit = (RETENTION_DAYS + OVERDUE_GRACE_DAYS) * 86400
    try:
        owners = list(root.iterdir())
    except OSError:
        return Result("md_overdue", "ok", "MD root not readable by the monitor (not checked)")
    for owner in owners:
        try:
            if not HEX32.match(owner.name) or owner.is_symlink() or not owner.is_dir():
                continue
            jobs = list(owner.iterdir())
        except OSError:
            unreadable += 1
            continue
        for job in jobs:
            meta = job / "meta.json"
            try:
                if not HEX32.match(job.name) or job.is_symlink() or not meta.is_file():
                    continue
                m = json.loads(meta.read_text())
                age = now - float(m["created"])
                state = m.get("state")
            except PermissionError:
                unreadable += 1
                continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            total += 1
            if state in ("done", "failed") and age > limit:
                overdue += 1
            elif state in ("queued", "running") and age > STALE_AFTER_S + 86400:
                stale += 1
    if overdue or stale:
        return Result(
            "md_overdue",
            "warn",
            f"{overdue} finished job folders past retention + {OVERDUE_GRACE_DAYS} days and {stale} stuck queued/running: is the maintenance runner working?",
        )
    note = f", {unreadable} not readable by the monitor (skipped)" if unreadable else ""
    return Result("md_overdue", "ok", f"{total} job folders checked, none overdue{note}")


# ------------------------------------------------------------------------------------------------------- maintenance
def check_maintenance(root: Path, max_age_h: float, now: float | None = None) -> Result:
    """The maintenance runner writes <MD root>/.maintenance_status.json after every run (backend/maintenance/runner.py)."""
    now = time.time() if now is None else now
    status = root / ".maintenance_status.json"
    if not status.is_file():
        return Result("maintenance", "warn", "no maintenance run has been recorded yet")
    try:
        data = json.loads(status.read_text())
        finished = dt.datetime.strptime(data["finished_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    except (OSError, ValueError, KeyError):
        return Result("maintenance", "crit", "the maintenance status file is unreadable")
    age_h = (now - finished.timestamp()) / 3600
    if not data.get("ok"):
        steps = ", ".join(str(x)[:40] for x in list(data.get("failed_steps") or [])[:6])
        return Result(
            "maintenance",
            "crit",
            f"the last maintenance run FAILED {age_h:.1f} h ago (steps: {steps or '?'})",
        )
    if age_h > max_age_h:
        return Result(
            "maintenance",
            "crit",
            f"the last maintenance run was {age_h:.1f} h ago (limit {max_age_h:.0f} h): is the runner alive?",
        )
    return Result("maintenance", "ok", f"last maintenance run {age_h:.1f} h ago")


# ------------------------------------------------------------------------------------------------------------ backup
def check_backup(directory: Path, max_age_h: float, now: float | None = None) -> Result:
    now = time.time() if now is None else now
    status = directory / "last_backup.json"
    if not status.is_file():
        return Result("backup", "warn", "no backup has completed yet (last_backup.json missing)")
    try:
        data = json.loads(status.read_text())
        finished = dt.datetime.strptime(data["finished_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    except (OSError, ValueError, KeyError):
        return Result("backup", "crit", "last_backup.json is unreadable")
    age_h = (now - finished.timestamp()) / 3600
    if not data.get("ok"):
        return Result(
            "backup",
            "crit",
            f"the last backup run FAILED {age_h:.0f} h ago: {str(data.get('error', ''))[:200]}",
        )
    if age_h > max_age_h:
        return Result(
            "backup", "crit", f"the last successful backup is {age_h:.0f} h old (limit {max_age_h:.0f} h)"
        )
    return Result("backup", "ok", f"last backup {age_h:.0f} h ago")


# ------------------------------------------------------------------------------------------------------------- logs
# Patterns for personal data and secrets that must never appear in log output. Only the PATTERN NAME and the line number
# are ever reported, never the matched text.
SCAN_PATTERNS: dict[str, re.Pattern[str]] = {
    "email address": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+"),
    "JWT": re.compile(r"\beyJ[\w\-]{5,}\.[\w\-]{5,}\.[\w\-]*"),
    "session or CSRF cookie": re.compile(r"(?i)\bmetis_(?:session|csrf)\s*[=:]\s*[^\s\"\[]{6,}"),
    "bearer token": re.compile(r"(?i)\bbearer\s+(?!\[REDACTED\])[\w\-.~+/]{8,}"),
    "credential in a URL": re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s/@:]+:(?!\[REDACTED\])[^\s/@]+@"),
    "token or password value": re.compile(
        r"(?i)\b(?:token|password|passwd|secret|api_?key)\"?\s*[=:]\s*\"?(?!\[REDACTED\]|\"?\s*$)[^\s\",}]{6,}"
    ),
    "SMILES-like or InChI value": re.compile(
        r"(?i)\b(?:smiles|inchi)\"?\s*[=:]\s*\"?(?!\[REDACTED\])[^\s\",}]{3,}|InChI=\S+"
    ),
    "molfile block": re.compile(r"M {2}END|V[23]000"),
    "query string with a token": re.compile(r"[?&](?:token|t|code)=[\w\-.]{16,}"),
}


def scan_text(text: str) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for n, line in enumerate(text.splitlines(), 1):
        for name, rx in SCAN_PATTERNS.items():
            if rx.search(line):
                hits.append((n, name))
    return hits


def check_log_config(path: Path) -> Result:
    """Every logger configured for uvicorn must use a handler with the redaction filter and the JSON formatter."""
    try:
        cfg = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return Result("log_config", "crit", f"{path} unreadable ({type(exc).__name__})")
    problems: list[str] = []
    filters = cfg.get("filters", {})
    redact = [k for k, v in filters.items() if str(v.get("()", "")).endswith("RedactionFilter")]
    if not redact:
        problems.append("no RedactionFilter defined")
    handlers = cfg.get("handlers", {})
    for hname, h in handlers.items():
        if not set(redact) & set(h.get("filters", [])):
            problems.append(f"handler {hname} has no redaction filter")
        if (
            str(cfg.get("formatters", {}).get(h.get("formatter", ""), {}).get("()", "")).endswith(
                "JsonFormatter"
            )
            is False
        ):
            problems.append(f"handler {hname} is not JSON formatted")
    loggers = cfg.get("loggers", {})
    for lname in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = loggers.get(lname)
        if not lg or not lg.get("handlers"):
            problems.append(f"logger {lname} has no handler")
        elif any(h not in handlers for h in lg["handlers"]):
            problems.append(f"logger {lname} uses an undefined handler")
        elif lg.get("propagate", True):
            problems.append(f"logger {lname} propagates to the root logger (bypasses the filter)")
    acc = loggers.get("uvicorn.access", {}).get("level", "NOTSET")
    if acc not in ("WARNING", "ERROR", "CRITICAL"):
        problems.append("uvicorn.access logs requests (URLs carry query strings)")
    if problems:
        return Result("log_config", "crit", "; ".join(problems))
    return Result("log_config", "ok", "all uvicorn loggers use the redaction filter and JSON formatter")


# ------------------------------------------------------------------------------------------------------------ alerting
def send_webhook(url: str, text: str, allow_http: bool = False) -> None:
    if not url.startswith("https://") and not allow_http:
        raise ValueError(
            "METIS_ALERT_WEBHOOK_URL must be https (set METIS_ALERT_ALLOW_HTTP=1 for a private http endpoint)"
        )
    body = json.dumps({"text": text, "content": text}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")  # noqa: S310
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
        r.read(256)


def send_mail(subject: str, text: str, env: dict[str, str]) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = env["METIS_ALERT_FROM"], env["METIS_ALERT_TO"], subject
    msg.set_content(text)
    host, port = env["METIS_ALERT_SMTP_HOST"], int(env.get("METIS_ALERT_SMTP_PORT") or 587)
    ctx = ssl.create_default_context()
    mode = (env.get("METIS_ALERT_SMTP_SECURITY") or ("ssl" if port == 465 else "starttls")).lower()
    if mode not in ("starttls", "ssl", "none"):
        raise ValueError("METIS_ALERT_SMTP_SECURITY must be starttls, ssl or none")
    if mode == "ssl":
        s: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
    else:
        s = smtplib.SMTP(host, port, timeout=15)
        if mode == "starttls":
            s.starttls(context=ctx)
    with s:
        if env.get("METIS_ALERT_SMTP_USER"):
            s.login(env["METIS_ALERT_SMTP_USER"], env.get("METIS_ALERT_SMTP_PASSWORD", ""))
        s.send_message(msg)


def send_alert(subject: str, text: str, env: dict[str, str] | None = None) -> int:
    """Send through every configured channel; returns how many succeeded. Failures are logged, never raised."""
    env = dict(os.environ if env is None else env)
    sent = 0
    if env.get("METIS_ALERT_WEBHOOK_URL"):
        try:
            send_webhook(
                env["METIS_ALERT_WEBHOOK_URL"], f"{subject}\n{text}", env.get("METIS_ALERT_ALLOW_HTTP") == "1"
            )
            sent += 1
        except Exception as exc:  # noqa: BLE001 - an alert failure must not stop the monitor; no URL in the log (it can embed a token)
            log(f"webhook alert failed ({type(exc).__name__})")
    if env.get("METIS_ALERT_SMTP_HOST") and env.get("METIS_ALERT_FROM") and env.get("METIS_ALERT_TO"):
        try:
            send_mail(subject, text, env)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            log(f"mail alert failed ({type(exc).__name__})")
    if not sent:
        log(f"ALERT (no channel delivered it): {subject} | {text}")
    return sent


class Notifier:
    """Alert on a change of state, and again every REMIND_EVERY_S while a check stays bad; announce recovery once."""

    def __init__(self, send=send_alert, now=time.time):
        self.send, self.now = send, now
        self.state: dict[str, tuple[str, float]] = {}

    def update(self, results: list[Result]) -> list[str]:
        sent: list[str] = []
        for r in results:
            prev_level, prev_at = self.state.get(r.name, ("ok", 0.0))
            t = self.now()
            if r.level != prev_level or (r.level != "ok" and t - prev_at >= REMIND_EVERY_S):
                if r.level == "ok":
                    self.send(f"[metis] RECOVERED: {r.name}", r.detail)
                else:
                    self.send(f"[metis] {r.level.upper()}: {r.name}", r.detail)
                sent.append(r.name)
                self.state[r.name] = (r.level, t)
            elif r.level == "ok":
                self.state[r.name] = ("ok", prev_at)
        return sent


# ----------------------------------------------------------------------------------------------------------------- main
def run_checks(env: dict[str, str]) -> list[Result]:
    results = [check_probe(env.get("METIS_PROBE_URL") or "http://app:8000/health/ready")]
    ext = env.get("METIS_PROBE_EXTERNAL_URL", "").strip()
    if ext:
        results.append(check_probe(ext, label="probe_external"))
        cert = check_certificate(ext)
        if cert:
            results.append(cert)
    root = Path(env.get("METIS_MD_ROOT") or "/var/lib/metis/md")
    results.append(
        check_disk(
            root,
            float(env.get("METIS_MONITOR_DISK_WARN_PCT") or 80),
            float(env.get("METIS_MONITOR_DISK_CRIT_PCT") or 90),
        )
    )
    results.append(check_md_overdue(root))
    results.append(check_maintenance(root, float(env.get("METIS_MONITOR_MAINTENANCE_MAX_AGE_H") or 3)))
    bdir = env.get("METIS_BACKUP_DIR")
    if bdir:
        results.append(check_backup(Path(bdir), float(env.get("METIS_MONITOR_BACKUP_MAX_AGE_H") or 36)))
    return results


def report(results: list[Result]) -> int:
    for r in results:
        log(f"{r.level.upper():4} {r.name}: {r.detail}")
    worst = max(LEVELS[r.level] for r in results) if results else 0
    return {0: 0, 1: 2, 2: 1}[worst]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--loop", type=int, metavar="SECONDS", help="repeat forever (min 10)")
    a = sub.add_parser("alert")
    a.add_argument("--message", required=True)
    a.add_argument("--subject", default="[metis] ALERT")
    s = sub.add_parser("scan-logs")
    s.add_argument("file", nargs="?", help="log file (default: stdin)")
    lc = sub.add_parser("log-config")
    lc.add_argument(
        "file", nargs="?", default=str(Path(__file__).resolve().parents[1] / "uvicorn_log_config.json")
    )
    args = ap.parse_args(argv)

    if args.cmd == "alert":
        return 0 if send_alert(args.subject, args.message) else 1
    if args.cmd == "scan-logs":
        text = Path(args.file).read_text(errors="replace") if args.file else sys.stdin.read()
        hits = scan_text(text)
        for n, name in hits[:50]:
            log(f"line {n}: possible {name}")
        log(f"{len(text.splitlines())} lines scanned, {len(hits)} findings")
        return 1 if hits else 0
    if args.cmd == "log-config":
        r = check_log_config(Path(args.file))
        log(f"{r.level.upper()} {r.name}: {r.detail}")
        return 0 if r.level == "ok" else 1
    # check
    if args.loop is not None and args.loop < 10:
        ap.error("--loop must be at least 10 seconds")
    env = dict(os.environ)
    if args.loop is None:
        results = run_checks(env)
        code = report(results)
        bad = [r for r in results if r.level != "ok"]
        if bad:
            send_alert(
                "[metis] checks failing", "\n".join(f"{r.level.upper()} {r.name}: {r.detail}" for r in bad)
            )
        return code
    notifier = Notifier()
    while True:
        results = run_checks(env)
        report(results)
        notifier.update(results)
        time.sleep(args.loop)


if __name__ == "__main__":
    sys.exit(main())
