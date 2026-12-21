"""Entry point of the worker VM: `python -m backend.burst.worker_main --host 0.0.0.0 --port 8443`.

Needs METIS_BURST_SECRET (the same value as on the API host) and, optionally, METIS_BURST_WORK_ROOT. METIS_BURST_MODE must
be off here: a worker that dispatched jobs to another worker would loop. TLS is terminated in front of it (Caddy) or by
uvicorn's --ssl-* options; the access log is off because it would print request paths."""

from __future__ import annotations

import argparse
import os
import sys

from . import settings


def build():
    if settings.mode() != "off":
        raise settings.BurstConfigError("METIS_BURST_MODE must be off on the worker")
    from .worker_service import create_worker_app

    return create_worker_app(settings.secret())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Metis burst worker")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--ssl-keyfile")
    ap.add_argument("--ssl-certfile")
    a = ap.parse_args(argv)
    os.environ["METIS_DOCKPREP_FETCH"] = os.environ["METIS_QSAR_FETCH"] = "0"  # the API host stages downloads; the worker never fetches
    import uvicorn

    try:
        app = build()
    except settings.BurstConfigError as exc:
        print(f"refused to start: {exc}", file=sys.stderr)
        return 1
    uvicorn.run(
        app,
        host=a.host,
        port=a.port,
        access_log=False,
        log_level=os.environ.get("METIS_BURST_LOG_LEVEL", "warning"),
        ssl_keyfile=a.ssl_keyfile,
        ssl_certfile=a.ssl_certfile,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
