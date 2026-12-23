"""Start, stop and watch the GROMACS run of a prepared system (the bundle's own run.sh; nothing the user typed is executed).

State is <job>/run_state.json (pid, started, stop). The shell wrapper writes run.exit when it ends, so a finished run is
read from that file and never from a process that may have been reused. Off unless METIS_MD_RUN=1: a run holds a GPU for
hours, so the operator turns it on deliberately. At most METIS_MD_MAX_RUNS (default 1) run at once; others get 409."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess  # nosec B404 - fixed argv, no shell string from users
import threading
import time
from pathlib import Path

from . import store
from .errors import MdprepError

STAGES = ["em", "nvt", "npt1", "npt2", "npt3", "npt4", "prod"]
_STAGE_NAME = re.compile(r"^[a-z][a-z0-9]{0,11}$")


def stages(run: Path) -> list[str]:
    """Stage names of this system: stages.json (written by an advanced build) or the standard list. A file that is not an
    ordered list from em to prod of plain names is ignored, so a damaged file cannot change which files are read."""
    try:
        s = json.loads((run / "stages.json").read_text())
    except (OSError, ValueError):
        return STAGES
    ok = isinstance(s, list) and 3 <= len(s) <= 12 and s[0] == "em" and s[-1] == "prod" and len(set(s)) == len(s)
    return s if ok and all(isinstance(x, str) and _STAGE_NAME.match(x) for x in s) else STAGES
_ENV_PASS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "AMBERHOME",
    "GMXLIB",
    "GMXBIN",
    "GMXDATA",
    "GMXPREFIX",
    "LD_LIBRARY_PATH",
    "CUDA_VISIBLE_DEVICES",
    "CUDA_HOME",
    "OMP_NUM_THREADS",
)
_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("METIS_MD_RUN") == "1"


def mdp_value(f: Path, key: str, default: str | float = 0) -> str | float:
    if f.exists():
        m = re.search(rf"^\s*{re.escape(key)}\s*=\s*([^\s;]+)", f.read_text(), re.M)
        if m:
            return m.group(1)
    return default


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _state(d: Path) -> dict | None:
    f = d / "run_state.json"
    return json.loads(f.read_text()) if f.exists() else None


def _running(d: Path) -> bool:
    st = _state(d)
    return st is not None and not (d / "run" / "run.exit").exists() and _alive(st["pid"])


def slots_in_use() -> int:
    n = 0
    for d in store._job_dirs():  # generated-id folders only: not *.deleting leftovers or the bilayer cache
        try:
            if (d / "run_state.json").exists() and _running(d):
                n += 1
        except (OSError, ValueError, KeyError):
            continue
    return n


def start(d: Path) -> None:
    run = d / "run"
    if not enabled():
        raise MdprepError("run_disabled", "Running simulations is not enabled on this server.", 503)
    if not (shutil.which("gmx_mpi") or shutil.which("gmx")):
        raise MdprepError("tools_missing", "This server lacks: gromacs.", 503)
    if not (run / "run.sh").exists() or not (run / "system.gro").exists():
        raise MdprepError("not_ready", "This job has no prepared system.", 409)
    with _lock:
        if _running(d):
            raise MdprepError("already_running", "This system is already running.", 409)
        if slots_in_use() >= int(os.environ.get("METIS_MD_MAX_RUNS", "1")):
            raise MdprepError("busy", "The server is running another simulation; try again later.", 409)
        for f in ("run.exit", "run.log"):
            (run / f).unlink(missing_ok=True)
        env = {k: os.environ[k] for k in _ENV_PASS if k in os.environ}
        pr = subprocess.Popen(  # noqa: S603 # nosec B603 - fixed argv, the generated run.sh, scrubbed env
            ["bash", "-c", "./run.sh > run.log 2>&1; echo $? > run.exit"],  # noqa: S607
            cwd=run,
            env=env,
            start_new_session=True,
        )
        (d / "run_state.json").write_text(json.dumps({"pid": pr.pid, "started": time.time(), "stop": False}))
        threading.Thread(target=pr.wait, daemon=True).start()  # reap the shell when it ends


def stop(d: Path) -> None:
    st = _state(d)
    if not st or not _running(d):
        raise MdprepError("not_running", "Nothing is running for this system.", 409)
    (d / "run_state.json").write_text(json.dumps({**st, "stop": True}))
    os.killpg(st["pid"], signal.SIGTERM)  # mdrun writes a checkpoint and exits


def progress(run: Path, started: float | None) -> dict:
    names = stages(run)
    md = [s for s in names if s != "em"]
    ps = {
        s: int(mdp_value(run / f"{s}.mdp", "nsteps")) * float(mdp_value(run / f"{s}.mdp", "dt", 0.002))
        for s in md
    }
    total = sum(ps.values())
    cur = None
    for s in names:
        if (run / f"{s}.log").exists():
            cur = s
    t = 0.0
    if cur and cur != "em":
        tail = (run / f"{cur}.log").read_text(errors="replace")[-30000:]
        hits = re.findall(r"Step\s+Time\s*\n\s*\d+\s+([\d.]+)", tail)
        t = float(hits[-1]) if hits else 0.0
        prev = sum(ps[x] for x in md[: md.index(cur)])
        t = t if t >= prev else prev + t
    out = {"stage": cur, "done_ns": round(t / 1000, 3), "total_ns": round(total / 1000, 3)}
    if started and t > 0:
        rate = t / 1000 / (time.time() - started) * 86400
        out["ns_per_day"] = round(rate, 1)
        out["eta_h"] = round((total - t) / 1000 / rate * 24, 2) if rate > 0 else None
    return out


def status(d: Path) -> dict:
    run, st = d / "run", _state(d)
    if st is None:
        return {"status": "idle", "enabled": enabled()}
    if (run / "run.exit").exists():
        code = (run / "run.exit").read_text().strip()
        s = "finished" if code == "0" else ("stopped" if st.get("stop") else "failed")
    elif _alive(st["pid"]):
        s = "running"
    else:
        s = "stopped" if st.get("stop") else "failed"
    out = {"status": s, "enabled": enabled(), **progress(run, st["started"])}
    if s in ("failed", "stopped") and (run / "run.log").exists():
        out["log_tail"] = "\n".join((run / "run.log").read_text(errors="replace").splitlines()[-12:])
    return out
