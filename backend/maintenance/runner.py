"""Maintenance runner: calls the migration-0004 purge functions and logs only counts.

    python -m backend.maintenance                 run once, exit 0 / non-zero on error
    python -m backend.maintenance --loop 3600     run every 3600 s until stopped

The last steps also remove finished MD prep job folders older than the retention period from METIS_MD_ROOT and
finished QSAR job folders from METIS_QSAR_ROOT (directory steps, not database ones).

Connects as the app role (METIS_DATABASE_URL), the only setting it needs (backend.core.settings.DbSettings).
The functions enforce their own safety floors in the database (rate buckets older than 2 h, expired
revocations, never-verified sign-ups older than the given age, min
1 day), so this process cannot widen what it deletes. Logs never contain emails, ids or any user data.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.core.db import make_engine, make_session_factory, request_session
from backend.core.settings import get_db_settings

log = logging.getLogger("metis.maintenance")

UNVERIFIED_MAX_AGE = timedelta(days=7)
MIN_LOOP_INTERVAL_S = 60

_STEPS: tuple[tuple[str, str], ...] = (
    ("rate_limit_buckets", "SELECT rate_limit_purge()"),
    ("session_revocations", "SELECT session_purge_expired()"),
    ("unverified_accounts", "SELECT auth_purge_unverified(make_interval(secs => :age))"),
)


def _purge_mdprep() -> int:
    """Remove finished MD prep job folders past the retention period (backend.mdprep.store.purge_old).

    Not a database step: it works on the METIS_MD_ROOT directory. Imported lazily so an import problem fails
    only this step."""
    from backend.mdprep import store

    return store.purge_old()


def _purge_qsar() -> int:
    """Remove finished QSAR job folders past the retention period and mark jobs whose worker is gone as failed
    (backend.qsar.store.purge_old, which reaps first). Works on the METIS_QSAR_ROOT directory, not the
    database. Imported lazily so an import problem fails only this step."""
    from backend.qsar import store

    return store.purge_old()


STATUS_NAME = ".maintenance_status.json"


def _record_status(ok: bool, counts: dict[str, int], failed: list[str]) -> None:
    """Write this run's outcome next to the MD job folders, where the monitor (deploy/ops/healthcheck.py)
    reads it to alert on a failed or missing run. Only step names and counts: no paths, ids or user data.
    Skipped unless METIS_MD_ROOT is set; a write problem never fails the run."""
    root = os.environ.get("METIS_MD_ROOT")
    if not root:
        return
    path = Path(root) / STATUS_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "finished_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "ok": ok,
                    "failed_steps": failed,
                    "counts": counts,
                }
            )
        )
        tmp.replace(path)
    except OSError as exc:
        log.error("could not write the maintenance status file (%s)", type(exc).__name__)


def run_once(factory: sessionmaker[Session]) -> dict[str, int]:
    """Run every purge in its own transaction (one failing step does not hide the others) and return counts.

    Raises RuntimeError after all steps ran if any step failed; the message carries step names only.
    """
    counts: dict[str, int] = {}
    failed: list[str] = []
    for name, sql in _STEPS:
        try:
            with request_session(factory, None) as s:
                n = s.execute(text(sql), {"age": UNVERIFIED_MAX_AGE.total_seconds()} if ":age" in sql else {})
                counts[name] = int(n.scalar_one() or 0)
        except Exception as exc:  # noqa: BLE001 - class name only: DB messages can carry row data
            failed.append(name)
            log.error("maintenance step failed: %s (%s)", name, type(exc).__name__)
    try:
        counts["mdprep_jobs"] = _purge_mdprep()
    except Exception as exc:  # noqa: BLE001 - class name only; paths and job ids stay out of the logs
        failed.append("mdprep_jobs")
        log.error("maintenance step failed: mdprep_jobs (%s)", type(exc).__name__)
    try:
        counts["qsar_jobs"] = _purge_qsar()
    except Exception as exc:  # noqa: BLE001 - class name only; paths and job ids stay out of the logs
        failed.append("qsar_jobs")
        log.error("maintenance step failed: qsar_jobs (%s)", type(exc).__name__)
    log.info("maintenance done: %s", " ".join(f"{k}={v}" for k, v in counts.items()))
    _record_status(not failed, counts, failed)
    if failed:
        raise RuntimeError("maintenance steps failed: " + ", ".join(failed))
    return counts


def _loop(factory: sessionmaker[Session], interval_s: int) -> int:
    stop = threading.Event()

    def _halt(_sig: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _halt)
    signal.signal(signal.SIGINT, _halt)
    rc = 0
    while not stop.is_set():
        try:
            run_once(factory)
            rc = 0
        except Exception:  # noqa: BLE001 - already logged by name; keep looping, report the last outcome
            rc = 1
        stop.wait(interval_s)
    return rc


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m backend.maintenance", description=__doc__.split("\n")[0])
    ap.add_argument(
        "--loop", type=int, metavar="SECONDS", help=f"repeat every N seconds (min {MIN_LOOP_INTERVAL_S})"
    )
    args = ap.parse_args(argv)
    if args.loop is not None and args.loop < MIN_LOOP_INTERVAL_S:
        ap.error(f"--loop must be at least {MIN_LOOP_INTERVAL_S} seconds")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        factory = make_session_factory(make_engine(settings=get_db_settings()))
    except Exception as exc:  # noqa: BLE001 - settings errors are names-only by design; never echo the URL
        log.error("cannot start: %s", type(exc).__name__)
        return 2
    if args.loop is not None:
        return _loop(factory, args.loop)
    try:
        run_once(factory)
    except Exception:  # noqa: BLE001 - logged by run_once
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
