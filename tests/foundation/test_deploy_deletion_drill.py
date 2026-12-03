"""deploy/ops/deletion_drill.py against the real FastAPI app on a live local port with a real (pgserver) database."""

from __future__ import annotations

import importlib.util
import os
import socket
import sys
import threading
import time
from pathlib import Path

import psycopg
import pytest
import uvicorn

os.environ.setdefault("METIS_SECRET_KEY", "test-only-secret-key-0123456789abcdefghij")
os.environ["METIS_ENV"] = "test"

from backend.accounts import hooks  # noqa: E402
from backend.accounts.config import AccountsConfig  # noqa: E402
from backend.accounts.mailer import InMemoryMailer  # noqa: E402
from backend.core.db import make_engine, make_session_factory  # noqa: E402
from backend.core.settings import get_settings  # noqa: E402
from backend.jobs import deps  # noqa: E402
from backend.main import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("metis_drill_mod", ROOT / "deploy/ops/deletion_drill.py")
drill = importlib.util.module_from_spec(spec)
sys.modules["metis_drill_mod"] = drill
spec.loader.exec_module(drill)


@pytest.fixture(scope="module")
def live(pg, app_url):
    get_settings.cache_clear()
    engine = make_engine(app_url)
    app = create_app()
    factory = make_session_factory(engine)
    app.state.session_factory = factory
    app.dependency_overrides[deps.get_factory] = lambda: factory
    app.state.accounts_config = AccountsConfig(
        signup_mode="open",
        bcrypt_cost=4,
        terms_version="2026-01",
        cookie_secure=True,  # as in production: the drill must cope with Secure cookies over plain http
        rl_login_ip=(10_000, 300),
    )
    app.state.mailer = InMemoryMailer()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=10)
    engine.dispose()
    get_settings.cache_clear()


@pytest.fixture
def md_root(tmp_path, monkeypatch):
    root = tmp_path / "md"
    root.mkdir()
    monkeypatch.setenv("METIS_MD_ROOT", str(root))
    return root


def run_drill(live, pg, md_root, capsys, *extra):
    rc = drill.main(["--base-url", live, "--admin-db-url", pg, "--md-root", str(md_root), *extra])
    return rc, capsys.readouterr().out


def test_drill_against_the_real_app_passes_everything_including_the_md_folders(live, pg, md_root, capsys):
    rc, out = run_drill(live, pg, md_root, capsys)
    assert rc == 0 and "FAIL" not in out and "RESULT: PASSED" in out, out
    for expected in (
        "MD prep job folders of the user are removed",
        "no row is left in the account table or any table with an owner_id column",
        "the old session cookie is rejected",
        "signing in again fails",
        "backups_purge_due is about 30 days away",
        "the audit log never holds the email address",
    ):
        assert any(ln.startswith("PASS") and expected in ln for ln in out.splitlines()), out
    assert "project" in out and "lead_manual_session" in out  # every owner table was inspected
    with psycopg.connect(pg, autocommit=True) as c:  # the throwaway account and its leftovers were cleaned up
        assert (
            c.execute(
                "SELECT count(*) FROM app_user WHERE email_lower LIKE %s", ("%@metis-drill.invalid",)
            ).fetchone()[0]
            == 0
        )
    assert not any(md_root.iterdir()), list(md_root.rglob("*"))


def test_without_the_mdprep_hook_the_drill_fails_and_the_retention_flag_makes_it_a_warning(
    live, pg, md_root, capsys, monkeypatch
):
    monkeypatch.setattr(
        hooks,
        "_deleted",
        [h for h in hooks._deleted if getattr(h, "__module__", "") != "backend.mdprep.router"],
    )
    rc, out = run_drill(live, pg, md_root, capsys)
    fails = [ln for ln in out.splitlines() if ln.startswith("FAIL")]
    assert rc == 1 and len(fails) == 1 and "MD prep job folders" in fails[0], out
    rc, out = run_drill(live, pg, md_root, capsys, "--md-retention-ok")
    assert rc == 0 and "WARN" in out and "RESULT: PASSED" in out, out


def test_drill_detects_a_table_that_keeps_a_deleted_users_data(live, pg, md_root, capsys):
    with psycopg.connect(pg, autocommit=True) as c:
        c.execute(
            "CREATE TABLE drill_leak (id serial PRIMARY KEY, owner_id uuid NOT NULL)"
        )  # no FK, no cascade

    def leak(_app, uid):
        with psycopg.connect(pg, autocommit=True) as c:
            c.execute("INSERT INTO drill_leak (owner_id) VALUES (%s)", (uid,))

    hooks.on_account_deleted(leak)
    try:
        rc, out = run_drill(live, pg, md_root, capsys, "--md-retention-ok")
    finally:
        hooks._deleted.remove(leak)
        with psycopg.connect(pg, autocommit=True) as c:
            c.execute("DROP TABLE drill_leak")
    assert rc == 1 and "left: {'drill_leak': 1}" in out, out


def test_old_backups_are_reported(live, pg, md_root, capsys, tmp_path):
    bd = tmp_path / "backups"
    bd.mkdir()
    (bd / "metis-db-20200101T000000Z.dump.age").write_bytes(b"x")
    (bd / "metis-db-20200101T000000Z.json").write_text("{}")
    rc, out = run_drill(live, pg, md_root, capsys, "--md-retention-ok", "--backup-dir", str(bd))
    assert (
        rc == 1
        and "no backup is older than the 30-day purge window" in out
        and "metis-db-20200101T000000Z.dump.age" in out
    )


def test_missing_arguments_and_unreachable_api(pg, capsys, monkeypatch):
    for k in ("METIS_DRILL_BASE_URL", "METIS_DRILL_ADMIN_DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    assert drill.main([]) == 2
    rc = drill.main(["--base-url", "http://127.0.0.1:1", "--admin-db-url", pg])
    assert rc == 1 and "drill aborted" in capsys.readouterr().out
