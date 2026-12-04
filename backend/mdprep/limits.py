"""Size, time and concurrency limits for MD preparation and analysis jobs."""

from __future__ import annotations

MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # structure file
MAX_TRAJECTORY_BYTES = 2 * 1024**3  # one .xtc, streamed to disk
MAX_ACTIVE_PER_USER = 2
MAX_WORKERS = 2
MAX_RUNNING_PER_USER = 1  # in the runner pool: one user never holds both workers
MAX_QUEUED = 8  # jobs waiting for a worker (all users); the next submit is refused with 503 busy
MAX_JOBS_PER_USER = 50  # job folders (prepare, analyze, viewer, inspect) a user may hold; 429 job_limit
MAX_USER_BYTES = 10 * 1024**3  # all of one user's job folders on disk; 429 storage_quota
MAX_LIGAND_HEAVY_ATOMS = 120  # same limit as docking prep
RECENT_S = 900  # a job folder with a file modified this recently is in use: never purged or marked stale
SIM_LIVE_S = 24 * 3600  # run_state.json / run.log modified this recently: treat the simulation as alive
STALE_AFTER_S = (
    6 * 3600
)  # a RUNNING job whose `started` is older than this lost its worker (restart or crash); twice the longest timeout
STALE_QUEUED_S = (
    24 * 3600
)  # a QUEUED job is measured from `created`; the queue can legitimately wait this long:
# MAX_QUEUED (8) waiting jobs / MAX_WORKERS (2) x PREP_TIMEOUT_S (3 h) = 12 h worst case, doubled for margin
PREP_TIMEOUT_S = 3 * 3600  # AM1-BCC and tleap on a large system take minutes
ANALYSIS_TIMEOUT_S = 3600
INSPECT_TIMEOUT_S = 60
CHILD_MEM_BYTES = 8 * 1024**3
MAX_JOB_BYTES = 4 * 1024**3  # one job folder, trajectory included
RETENTION_DAYS = 14
