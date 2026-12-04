"""QSAR models (hosted qsarkit): curate a table of measured bioactivities, train and validate a model, predict with an
uncertainty interval and an applicability-domain flag. Invite-only preview, off unless METIS_ENABLE_QSAR is set.
Exposes `router`.

Trust boundary (see docs/THREAT_MODEL.md): user uploads are parsed as CSV text only and are never deserialised. The one
pickle-based file, the fitted model (`model.joblib`), is written by this service's own worker inside the job folder and
is loaded only by a sandboxed child, only after the path (owner folder, no symlinks) and a SHA-256 recorded at training
time have been checked (`backend/qsar/trust.py`)."""

from .router import router

__all__ = ["router"]
