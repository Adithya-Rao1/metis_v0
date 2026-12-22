"""Size, time and concurrency limits for QSAR jobs. Fixed in code (change with a release); documented in
docs/OPERATIONS.md ("QSAR limits")."""

from __future__ import annotations

# --- upload (checked before any job folder exists) ---
# The CSV travels base64-encoded inside a JSON body, and the proxy and the app cap /api JSON bodies at 2 MiB:
# 1_200_000 raw bytes are 1.6 MB of base64, which fits with room for the other fields.
MAX_CSV_BYTES = 1_200_000
MAX_ROWS = 10_000  # data rows (header excluded)
MAX_COLS = 100
MAX_COLNAME_LEN = 100
MAX_CELL_LEN = 1_000
MAX_SMILES_LEN = 400
MAX_HEAVY_ATOMS = (
    100  # rows with larger (or under 5 heavy atoms) structures are dropped in curation and counted there
)
MIN_STRUCTURES = 50  # unique usable structures after curation; fewer cannot be split, calibrated and tested
CLUSTER_MAX_STRUCTURES = 4_000  # the Butina cluster split is quadratic in memory
MAX_PREDICT_SMILES = 50

# --- per user ---
MAX_ACTIVE_PER_USER = 2  # queued or running
MAX_JOBS_PER_USER = 30  # job folders until the 14-day purge
MAX_USER_BYTES = 2 * 1024**3
MAX_JOB_BYTES = (
    400 * 1024**2
)  # one job folder; also the largest single file a worker may write (RLIMIT_FSIZE)

# --- workers (bounded, per-user-fair pool; same shape as mdprep) ---
MAX_WORKERS = 2
MAX_RUNNING_PER_USER = 1
MAX_QUEUED = 8  # all users; the next submit is refused with 503 busy
PREDICT_SLOTS = 2  # concurrent predict children
PREDICT_QUEUE_WAIT_S = 3.0

# --- time and memory ---
TIMEOUTS_S = {"fast": 300, "standard": 1200}  # wall clock of the training child; killed and failed `timeout`
FETCH_TIMEOUT_S = 120  # wall clock for the whole ChEMBL download
PREDICT_TIMEOUT_S = 60
CHILD_MEM_BYTES = 6 * 1024**3
CHILD_THREADS = (
    2  # BLAS / OpenMP / random-forest threads in a child (RLIMIT_CPU is thread-time, scaled by this)
)

# --- retention (same rules as MD prep) ---
RETENTION_DAYS = 14
RECENT_S = 900  # a job folder with a file modified this recently is in use: never purged or marked stale
STALE_AFTER_S = (
    3600  # a RUNNING job started longer ago than this lost its worker (longest run is 1200 s + fetch 120 s)
)
STALE_QUEUED_S = 6 * 3600  # 8 queued / 2 workers x 1320 s = 88 min worst case, rounded up generously

# --- ChEMBL (fetch is off unless METIS_QSAR_FETCH=1) ---
FETCH_HOST = "www.ebi.ac.uk"
FETCH_PATH_PREFIX = "/chembl/api/data/"
FETCH_ROWS = 10_000  # activity records kept; a larger target is truncated and the result says so
FETCH_PAGE = 200
FETCH_MAX_REQUESTS = 80
FETCH_MAX_BYTES = 60 * 1024**2  # all pages together
FETCH_PAGE_BYTES = 8 * 1024**2
FETCH_REQUEST_TIMEOUT_S = 20.0
FETCH_RETRIES = 2  # extra tries per request, transient failures only
FETCH_RETRY_PAUSE_S = 2.0
ACTIVITY_TYPES = ("IC50", "Ki", "Kd", "EC50")
TARGET_RE = r"^CHEMBL[0-9]{1,12}$"

LICENSE_NAME = "CC BY-SA 3.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/3.0/"
CHEMBL_URL = "https://www.ebi.ac.uk/chembl/"
FIGURES = ("fig_parity", "fig_models")
MAX_RUN_FILE_BYTES = 4 * 1024**2  # result files read back for the data route
MAX_DATA_POINTS = 5000
MAX_DATA_MODELS = 20
