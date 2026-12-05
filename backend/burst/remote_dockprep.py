"""Run one docking-prep op (ligand, protein, sites) on the worker. The answer has the same shape the local sandbox returns,
so the API code that calls it is unchanged; a burst failure becomes the same kind of DockprepError a busy or failed local
run gives. Nothing from the structure or SMILES is logged."""

from __future__ import annotations

import json
import logging

from backend.dockprep.errors import DockprepError

from .client import BurstClient
from .launcher import BurstError, Launcher

log = logging.getLogger("metis.burst")
SLACK_S = 600  # boot and transfer on top of the op's own timeout


def run(op: str, payload: dict, client: BurstClient, launcher: Launcher, timeout_s: float) -> dict:
    body = json.dumps(payload).encode()
    try:
        with launcher.lease():
            msg = client.dockprep(op, body, timeout_s + SLACK_S)
    except BurstError as exc:
        log.warning("dockprep burst %s failed (%s)", op, exc.code)
        if exc.code == "busy":
            raise DockprepError("busy", "Docking prep is busy; try again shortly.", 503) from None
        if exc.code == "timeout":
            raise DockprepError("timeout", "Preparation exceeded the time limit.", 504) from None
        raise DockprepError(
            "compute_unavailable", "Compute is unavailable right now. Try again in a few minutes.", 503
        ) from None
    if "error" in msg:
        e = msg["error"]
        raise DockprepError(str(e["code"]), str(e["message"]), int(e.get("status", 422)))
    return msg["ok"]
