"""App factory. Mounts each package's router if it exists (see backend/schemas/interfaces.py)."""

from __future__ import annotations

import contextlib
import importlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from sqlalchemy import text

from backend.accounts.config import AccountsConfig
from backend.accounts.deps import get_factory
from backend.accounts.hardening import install as install_hardening
from backend.accounts.mailer import build_mailer
from backend.core.settings import (
    attribution_enabled,
    get_settings,
    lead_studio_enabled,
    md_advanced_enabled,
    qsar_enabled,
)

# "leadstudio.server" = Lead Studio (Beta): router with the /lead prefix, Metis session required.
# Mounted only when METIS_ENABLE_LEAD_STUDIO is true (default off, invite-only preview).
ROUTERS = ("backend.accounts", "backend.projects", "backend.dockprep", "backend.mdprep", "backend.admin", "backend.agentapi", "backend.contact")
LEAD_ROUTERS = ("leadstudio.server",)
# "backend.qsar" = QSAR models (invite-only preview): mounted only when METIS_ENABLE_QSAR is true
# (default off); otherwise every /qsar/* request is a plain 404.
QSAR_ROUTERS = ("backend.qsar",)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """On a clean stop, end the Lead Studio run children and heavy workers (no process may outlive the app).
    The state exists only if a Lead Studio request built it; nothing is built here."""
    from backend.burst import settings as burst

    reaper = None
    if burst.enabled():
        from backend.burst import runtime

        reaper = runtime.start_idle_reaper()
    try:
        yield
    finally:
        if reaper is not None:
            reaper.set()
        state = getattr(app.state, "lead", None)
        if state is not None:
            # shutdown must not mask the server's own exit; nothing to log
            with contextlib.suppress(Exception):
                state.shutdown()


def create_app() -> FastAPI:
    app = FastAPI(title="Metis", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)

    # Built once, here: an invalid METIS_SIGNUP_MODE or METIS_ACCOUNTS_* value refuses startup instead of
    # failing every request (including /health) later. deps.get_config and the hardening middleware use it.
    app.state.accounts_config = AccountsConfig()
    from backend.burst import settings as burst

    if burst.enabled():  # a bad burst setting refuses startup instead of failing every heavy job later
        from backend.burst import runtime

        runtime.validate()
    install_hardening(app)
    # Production refuses to start without a real mail backend (Settings checks it); dev: console.
    app.state.mailer = build_mailer(get_settings())

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready(request: Request, response: Response) -> dict:
        """Readiness: can the app reach its database? Reads nothing else; no data and no error detail."""
        try:
            with get_factory(request)() as s:
                s.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001 - any failure means "not ready"; the reason is deliberately not exposed
            response.status_code = 503
            response.headers["Cache-Control"] = "no-store"
            return {"status": "unavailable"}
        return {"status": "ok"}

    lead_on = lead_studio_enabled()
    qsar_on = qsar_enabled()

    @app.get("/config")
    def public_config(response: Response) -> dict:
        """Public, no session: which optional features are switched on (the web hides the rest)."""
        response.headers["Cache-Control"] = "no-store"
        config = {
            "lead_studio": lead_on,
            "attribution": attribution_enabled(),
            "qsar": qsar_on,
            "md_advanced": md_advanced_enabled(),
            "qsar_fetch": False,
        }
        if qsar_on:
            from backend.qsar.chembl import fetch_enabled

            config["qsar_fetch"] = (
                fetch_enabled()
            )  # the ChEMBL option on the QSAR page, off unless METIS_QSAR_FETCH=1
        return config

    for mod in ROUTERS + (LEAD_ROUTERS if lead_on else ()) + (QSAR_ROUTERS if qsar_on else ()):
        try:
            m = importlib.import_module(mod)
        except ImportError:
            continue
        router = getattr(m, "router", None)
        if router is not None:
            app.include_router(router)
    return app


app = create_app()
