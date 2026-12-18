"""Edit the protocol of an already prepared system: regenerate the MDP files, run.sh and stages.json from a new Protocol.
Pure Python (no GROMACS needed); the structure and topology are not touched, except that the position-restraint files are
rebuilt when the restraint selection changes."""

from __future__ import annotations

import json
from pathlib import Path

from . import advanced as adv
from . import gromacs
from .changelog import ChangeLog
from .errors import MdprepError


def apply(d: Path, params: dict, protocol: adv.Protocol) -> dict:
    run = d / "run"
    if not (run / "system.top").exists():
        raise MdprepError("not_ready", "Prepare the system first.", 409)
    if (run / "run_state.json").exists() or (d / "run_state.json").exists():
        raise MdprepError("running", "A simulation was started for this system; edit the protocol before running it.", 409)
    prod_ns = protocol.prod.ns if protocol.prod.ns is not None else float(params.get("prod_ns", 100.0))
    adv.check_output_volume(prod_ns, protocol.output.xtc_every_ps)
    old = {p.name: p.read_text() for p in run.glob("*.mdp")}
    log = ChangeLog()
    try:
        for p in run.glob("*.mdp"):
            p.unlink()
        gromacs.add_restraints(run, ChangeLog(), protocol.restraints.selection)
        gromacs.write_protocol(
            run, bool(params.get("membrane", False)), float(params.get("prod_ns", 100.0)), float(params.get("temperature", 303.15)), log, protocol
        )
    except Exception:  # put the previous files back so the bundle is never left half-written
        for n, t in old.items():
            (run / n).write_text(t)
        raise
    spec_path = run / "recipe.json"
    try:
        spec = adv.AdvancedSpec.model_validate_json(spec_path.read_text())
    except (OSError, ValueError):
        spec = adv.AdvancedSpec()
    spec.protocol = protocol
    spec_path.write_text(spec.model_dump_json(indent=1))
    note = "\n## Protocol edited after preparation\n" + "\n".join(
        f"- {e.title}: " + "; ".join(f"{k}: {v}" for k, v in e.items) for e in log.entries
    )
    cl = run / "CHANGELOG.md"
    cl.write_text((cl.read_text() if cl.exists() else "# Change log\n") + note + "\n")
    stages = json.loads((run / gromacs.STAGES_FILE).read_text())
    return {"stages": stages, "prod_ns": prod_ns}
