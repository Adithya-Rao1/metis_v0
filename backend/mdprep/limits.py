"""Size, time and concurrency limits for MD preparation and analysis jobs."""

from __future__ import annotations

MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # structure file
MAX_TRAJECTORY_BYTES = 2 * 1024**3  # one .xtc, streamed to disk
MAX_ACTIVE_PER_USER = 2
MAX_WORKERS = 2
STALE_AFTER_S = (
    6 * 3600
)  # a queued/running job older than this lost its worker (restart or crash); twice the longest timeout
PREP_TIMEOUT_S = 3 * 3600  # AM1-BCC and tleap on a large system take minutes
ANALYSIS_TIMEOUT_S = 3600
INSPECT_TIMEOUT_S = 60
CHILD_MEM_BYTES = 8 * 1024**3
MAX_JOB_BYTES = 4 * 1024**3  # one job folder, trajectory included
RETENTION_DAYS = 14
