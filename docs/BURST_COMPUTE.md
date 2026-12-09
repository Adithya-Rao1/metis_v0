# Burst compute: a small always-on host plus a heavier VM that runs only while jobs need it

Status: DESIGN approved on the two points under Decisions; building (branch `new/burst-compute`). Nothing here is verified on a real host.

## Goal

The public host (web, API, Postgres, accounts) stays small and cheap. When a user submits ADMET inference or MD prep, the
heavy part runs on a larger VM that is started on demand and stopped when idle. Users see the same pages and the same
job states; only where the work happens changes.

## What moves and what stays

| Work | Today | With burst |
|---|---|---|
| Web pages, accounts, projects, Postgres, MinIO | API host | stays on the API host |
| ADMET inference (`registry.predict`, 20-model ensembles) | in the API process | worker VM |
| MD prep: `inspect`, `prepare`, `analyze`, `viewer` | child process on the API host | worker VM |
| QSAR training and predictions | child process on the API host | worker VM (the model is sent with each request; the API host never unpickles a worker file) |
| MD simulation ("run on this server", flag-gated) | `gmx mdrun` on the API host | not in the first cut (hours long, see decisions) |
| Docking prep (ligand, protein, sites) | child process | worker VM |

## Why this is a small change in the code

- Inference has one heavy call: `registry.predict(endpoint, smiles, n)` inside the `work` closure in
  `backend/predictions/routes.py`. `ModelRegistry` is a four-method Protocol (`backend/schemas/interfaces.py`). A
  `RemoteModelRegistry` that keeps `list_models`, `model_card` and `time_estimate_seconds` local (they read the manifest, not the
  weights) and sends only `predict` to the worker needs no change to the routes, the job queue or the database rows.
- MD prep already runs `worker.py <op> <job folder>` as a child process (`backend/mdprep/runner.py`, `_run`). The remote
  version sends the folder, runs the same worker there, and copies the folder back.

## Architecture

```
 browser --TLS--> API host (small, always on)                       worker VM (large, on demand)
                  Caddy, API, Postgres, MinIO                        worker service + the heavy tools
                  RemoteModelRegistry ----- signed HTTPS ----------> /v1/predict   (SMILES in, prediction out)
                  RemoteMdRunner      ----- signed HTTPS ----------> /v1/mdprep    (job folder in, folder out)
                  Launcher (Hetzner/DO API) --- start / stop ------> the VM itself
```

The worker VM has **no database password, no session secret, no user table and no outbound access to the API host's
storage**. It receives one job's inputs, returns its outputs, and deletes its copy.

## Components

1. **Worker service** (`backend/burst/worker_service.py`, runs on the worker VM). A small FastAPI app:
   - `POST /v1/predict` with `{endpoint, smiles[], ensemble_n}` returns the prediction details. It loads the registry from the
     local copy of the preview registry (`scripts/build_preview_registry.py` output).
   - `POST /v1/mdprep/{op}` takes the job folder as a tar stream (size capped like the existing per-job limit) and returns the
     resulting folder as a tar stream. It runs the existing `backend/mdprep/worker.py` with the existing rlimits.
   - `GET /health`. Every other route is 404.
   - Authentication: every request carries a timestamp, a nonce and an HMAC over method, path, body hash and timestamp, made
     with a shared secret (`METIS_BURST_SECRET`, in the two `.env` files only). Requests older than 60 s or with a reused
     nonce are refused. The VM's firewall allows port 443 only from the API host's IP, and the service also terminates TLS
     with a certificate the API host pins.
   - No request body, SMILES or job content is written to logs (class names and ids only, as elsewhere).
2. **Clients** (on the API host): `RemoteModelRegistry` and `RemoteMdRunner`, selected by `METIS_BURST_MODE`
   (`off` default, `static`, `hetzner`). `off` keeps today's behaviour exactly, so the feature can ship dark.
3. **Launcher** (`backend/burst/launcher.py`): `ensure_running()` and `stop()`. Implementations: `Static` (a fixed worker
   URL, used for tests and for an always-on worker, including the Lambda box), `Hetzner` (server create/delete from a prebuilt
   snapshot through the cloud API), and a `Fake` for tests. DigitalOcean can be added behind the same interface.
4. **Idle policy and cost guards**: keep the VM warm for `METIS_BURST_IDLE_S` after the last job (default 10 min), then
   delete or power off. Hard limits: one VM at a time, a maximum uptime per boot, a maximum number of boots per day, and a
   reaper on every API start that lists servers carrying the Metis label and removes any the API host does not know about.

## Data flow and privacy

- **Inference:** only canonical SMILES, the endpoint name and the ensemble size leave the API host. Nothing is stored on the
  worker. Results come back and are written to Postgres by the API host as today.
- **MD prep:** the job folder (uploaded structures, parameters, results) is copied to the worker for the run and **deleted
  there when the run ends**, whatever the outcome. A sweeper on the worker removes anything older than the longest job
  timeout. Account deletion on the API host already removes the owner's folders; it additionally asks the worker to purge
  the owner's job ids (best effort, and the sweeper is the backstop).
- The worker never learns the user's id or email: it sees a random job id.
- The privacy page and the threat model need a sentence that processing happens on a second server in the same provider and
  region. **That is legal wording for counsel and the owner.**

## Failure handling

| Situation | Behaviour |
|---|---|
| Launcher cannot start the VM | the job ends `failed` with a fixed error code, the user is told to retry; no silent hang |
| VM takes longer than `METIS_BURST_BOOT_S` (default 240 s) | same, and the launcher deletes the half-started server |
| Worker unreachable mid-job | one retry for inference (idempotent); MD prep ends `failed` with a clear code |
| API host restarts while a remote job runs | the existing "interrupted by restart" and stale-job rules apply; the reaper handles the VM |
| Worker out of memory or killed | same as a local child death today: `failed` with `limit` |
| Budget guard hit (boots per day, uptime) | new jobs queue with a clear message instead of starting the VM |

## Cost, roughly (verify prices; assumptions, not measurements)

The always-on API host can be the small shared-CPU machine. The worker is billed by the hour only while it exists. At a few
hours of heavy use a week this is a small fraction of an always-on large VM. A boot costs 1 to 3 minutes of delay for
the first job after idle; later jobs in the warm window start immediately. Predictions are already asynchronous with
progress polling, so a cold start shows as "queued" rather than as an error.

## Build order

1. Worker service, signing, the two clients and the `Fake`/`Static` launchers, with tests that need no cloud account. Includes
   a local end-to-end test: API app plus worker service in one process, real inference through the registry and a real MD
   prep op on a tiny system where the tools exist.
2. A real end-to-end run against the Lambda box as a `Static` worker (it already has the weights and the MD tools). This is
   the first verification that remote execution works.
3. The Hetzner launcher and the snapshot build script (the image holds the tools, the weights and the worker service).
   Verified only against a throwaway project and a mocked API in tests; a live boot needs your account.
4. Wire it behind `METIS_BURST_MODE`, add the privacy and threat-model text, the compose and runbook changes, then the full test suite.

## Decisions

Decided by the owner on 2026-12-04:

1. **Worker provider and lifecycle: Hetzner on demand.** Created from a prebuilt snapshot when a job arrives, deleted after the idle window.
   The Hetzner API token comes from the owner at the end; everything else is built and tested without it.
2. **MD scope: prep and analysis only** (`inspect`, `prepare`, `analyze`, `viewer`). The long GROMACS simulation stays as it is
   (flag-gated, off in the preview) and is not part of the first cut.

Still open (defaults above are guesses): the warm window and the budget caps, and the privacy wording for the second server
(counsel).

## Not covered / unverified

Everything: no code exists yet. The boot time of a snapshot-based VM, the real transfer times for large trajectories, and
whether a 4 GB result folder is practical to send back over HTTPS are unknown until step 2.
