"""Staging server for MD advanced mode: the real app and web/ on one origin, pgserver Postgres, MD prep run locally with
METIS_ENABLE_MD_ADVANCED on, and one disposable verified account. Run from the repo root with the tools on PATH:

    python scripts/staging_mdadv.py <state_dir> <port>

Binds 127.0.0.1 only; reach it through an SSH tunnel. Not for production use (in-memory mailer, synthetic registry)."""

from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tests" / "e2e", ROOT / "tests" / "dockprep", ROOT / "tests" / "admet"):
    sys.path.insert(0, str(p))

state = Path(sys.argv[1]).resolve()
port = int(sys.argv[2])
state.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("METIS_SECRET_KEY", secrets.token_hex(24))
os.environ["METIS_ENV"] = "test"
os.environ["METIS_ENABLE_MD_ADVANCED"] = "1"
os.environ["METIS_ENABLE_QSAR"] = "0"
os.environ["METIS_MD_ROOT"] = str(state / "md")
os.environ.setdefault("METIS_QSAR_ROOT", tempfile.mkdtemp(prefix="stg-qsar-"))

import httpx  # noqa: E402
import pgserver  # noqa: E402
import psycopg  # noqa: E402
import uvicorn  # noqa: E402
from onesite import Site  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from synth_registry import build_registry  # noqa: E402

from admet.registry import sync_db  # noqa: E402
from admet.registry.registry import FileModelRegistry  # noqa: E402
from backend.accounts.config import AccountsConfig  # noqa: E402
from backend.accounts.mailer import InMemoryMailer  # noqa: E402
from backend.core.db import make_engine, make_session_factory  # noqa: E402
from backend.core.migrate import apply_migrations  # noqa: E402
from backend.core.settings import get_settings  # noqa: E402
from backend.jobs import deps  # noqa: E402
from backend.jobs.queue import InProcessJobQueue  # noqa: E402
from backend.main import create_app  # noqa: E402

srv = pgserver.get_server(state / "pg", cleanup_mode="stop")
uri = srv.get_uri()
apply_migrations(uri)
with psycopg.connect(uri, autocommit=True) as c:
    c.execute("DROP ROLE IF EXISTS stg_app_login")
    c.execute("CREATE ROLE stg_app_login LOGIN PASSWORD 'staging-only' IN ROLE metis_app")
(state / "registry").mkdir(exist_ok=True)
reg_root = build_registry(state / "registry")
sync_db.sync(uri, reg_root, manifest_path=reg_root / "datasets.yaml")
u = make_url(uri.replace("postgresql://", "postgresql+psycopg://", 1))
url = u.set(username="stg_app_login", password="staging-only").render_as_string(hide_password=False)
get_settings.cache_clear()
engine = make_engine(url)
factory = make_session_factory(engine)
app = create_app()
app.state.session_factory = factory
app.state.accounts_config = AccountsConfig(signup_mode="open", bcrypt_cost=6, terms_version="2026-01", cookie_secure=False)
app.state.mailer = InMemoryMailer()
queue = InProcessJobQueue(max_workers=2)
registry = FileModelRegistry(reg_root)
app.dependency_overrides[deps.get_factory] = lambda: factory
app.dependency_overrides[deps.get_registry] = lambda: registry
app.dependency_overrides[deps.get_queue] = lambda: queue

import threading  # noqa: E402

server = uvicorn.Server(uvicorn.Config(Site(app, ROOT / "web"), host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)

email, pw = "staging@metis.example", secrets.token_urlsafe(12)
with httpx.Client(base_url=f"http://127.0.0.1:{port}/api") as h:
    h.get("/auth/csrf")
    hdr = {"X-CSRF-Token": h.cookies.get("metis_csrf", "")}
    r = h.post("/auth/register", json={"email": email, "password": pw, "accepted_terms_version": "2026-01"}, headers=hdr)
    assert r.status_code == 202, r.text
    tok = [t for k, e, t in app.state.mailer.outbox if k == "verify" and e == email][-1]
    r = h.post("/auth/verify", json={"token": tok}, headers=hdr)
    assert r.status_code in (200, 204), r.text
(state / "credentials.json").write_text(json.dumps({"email": email, "password": pw}))
os.chmod(state / "credentials.json", 0o600)
print(f"READY http://127.0.0.1:{port}/mdprep.html", flush=True)
while True:
    time.sleep(3600)
