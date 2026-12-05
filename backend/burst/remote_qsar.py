"""QSAR predictions on the worker. A fitted model is a pickle, and loading one runs code. When training happened on the
worker, the API host must not unpickle what the worker wrote, so a prediction ships the model and its meta to the worker
and the worker loads it in its own sandboxed child. The API host only parses the small JSON answer."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from backend.qsar import limits
from backend.qsar.errors import QsarError

from . import tarsafe
from .client import BurstClient
from .launcher import BurstError, Launcher

SLACK_S = 600


def predict(d: Path, smiles: list[str], client: BurstClient, launcher: Launcher) -> bytes:
    """The sandbox's raw 'METIS_RESULT:' line for the job in `d`, produced on the worker."""
    scratch = Path(tempfile.mkdtemp(prefix="metis-burst-q-"))
    sent = False
    try:
        stage = scratch / "stage"
        (stage / "run").mkdir(parents=True)
        shutil.copyfile(d / "meta.json", stage / "meta.json")
        shutil.copyfile(d / "run" / "model.joblib", stage / "run" / "model.joblib")
        (stage / "predict_in.json").write_bytes(json.dumps({"smiles": smiles}).encode())
        archive, result, out = scratch / "in.tar", scratch / "out.tar", scratch / "out"
        tarsafe.pack_dir(stage, archive)
        out.mkdir()
        with launcher.lease():
            sent = True
            client.run_job(
                "qsar",
                "predict",
                d.name,
                archive,
                result,
                limits.PREDICT_TIMEOUT_S + SLACK_S,
                2 * 1024 * 1024,
            )
        tarsafe.extract_safe(result, out, 2 * 1024 * 1024)
        line = out / "predict_out.json"
        if not line.is_file():
            raise QsarError("limit", "The prediction failed.", 422)
        return line.read_bytes()
    except BurstError as exc:
        if exc.code == "busy":
            raise QsarError("busy", "Predictions are busy; try again shortly.", 503) from None
        if exc.code == "timeout":
            raise QsarError("timeout", "The prediction exceeded the time limit.", 504) from None
        raise QsarError(
            "compute_unavailable", "Compute is unavailable right now. Try again in a few minutes.", 503
        ) from None
    except (tarsafe.UnsafeArchive, OSError):
        raise QsarError("limit", "The prediction failed.", 422) from None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        if sent:
            client.purge(d.name)
