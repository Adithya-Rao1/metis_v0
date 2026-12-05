# Burst worker runbook

The API host stays small. Heavy work (model predictions, and the MD `prepare`, `analyze` and `viewer` steps) runs on a
bigger Hetzner server that is created when a job arrives and deleted after `METIS_BURST_IDLE_S` (default 10 minutes).
Design and threat model: `docs/BURST_COMPUTE.md`.

Runs on the worker: model predictions; MD `prepare`, `analyze` and `viewer`; docking prep (ligand, protein, sites); QSAR
training and QSAR predictions. Stays on the API host: MD `inspect`, structure depictions (small and frequent), the
optional local GROMACS run (`METIS_MD_RUN`, off by default), and the ChEMBL download.

- A QSAR model is a pickle. When training ran on the worker, predictions also run on the worker (the model is sent with
  each request) so the API host never loads a file the worker wrote. If you later turn burst off, models trained on the
  worker would be loaded locally; delete them or retrain first.
- Deleting a running QSAR job (or the account) tells the worker to kill its copy and delete the folder, best effort. If the
  worker cannot be reached, the job's own time limit and the worker's hourly sweep clean up.
- The worker enforces its own time, memory and concurrency limits (the same code as the API host); the API host's limits on
  jobs per user and queue length are unchanged.

## What you need to do (owner)

1. Create a Hetzner Cloud project and an **API token with read and write** access (Security, API tokens). Put it only in the
   API host's `.env` as `METIS_BURST_HCLOUD_TOKEN`. Never in git, never on the worker.
2. Build the snapshot once (below) and put its numeric id in `METIS_BURST_SNAPSHOT_ID`.
3. Create a Hetzner **firewall** that allows TCP 8443 only from the API host's public IP; put its id in
   `METIS_BURST_FIREWALL_ID`. Without it the port is open to the internet (requests are still signed, but do not rely on that).
4. Generate `METIS_BURST_SECRET` (at least 32 characters, `openssl rand -hex 32`). The same value goes in the API host's
   `.env`; it reaches the worker through cloud-init at boot.
5. Set a **spending limit alert** in Hetzner. The app also caps boots (`METIS_BURST_MAX_BOOTS_PER_DAY`, default 12) and one
   boot's life (`METIS_BURST_MAX_UPTIME_S`, default 6 h).
6. Review the privacy wording about a second server with counsel (jobs are sent to it and deleted when each finishes).

## Build the snapshot (on a throwaway Hetzner server, same location as production)

1. Create a server (Ubuntu 24.04, type `cpx41` or the one you will use). Install: python 3.12, the Metis app requirements
   (`requirements.txt`; the worker child imports the whole `backend` package, no database is used), the Chemprop/torch CPU
   stack from `ml/requirements.txt`, and the MD tools (AmberTools, GROMACS if prep needs it, pdb2pqr, packmol, gemmi, parmed,
   MDAnalysis).
2. Copy the code to `/opt/metis` (venv in `/opt/metis/venv`, tools in `/opt/metis/mdenv`), and the model bundles
   (`manifest.json` and `artifacts/` for logd, ksol, mppb) to `/opt/metis/ml/registry/`.
3. Create user `metis` and `/var/lib/metis-worker` owned by it.
4. Make the TLS certificate. The name is fixed, not the address:
   `openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj /CN=metis-worker -addext subjectAltName=DNS:metis-worker -keyout /etc/metis/worker-key.pem -out /etc/metis/worker-cert.pem`
   Key mode 0600 owned by `metis`. Copy **worker-cert.pem** to the API host and set `METIS_BURST_CA_FILE` to it and
   `METIS_BURST_TLS_NAME=metis-worker`. (The key lives only in the private snapshot.)
5. Install `deploy/burst/metis-worker.service`, `systemctl enable metis-worker`. Create an empty `/etc/metis-burst.env`
   (cloud-init rewrites it at each boot).
6. Remove shell history and ssh keys you do not want in the image, power off, take a snapshot, delete the server.
7. Test: set `METIS_BURST_MODE=hetzner` on a staging API and run one prediction and one MD prep. Check in the Hetzner console
   that the server appears and is deleted after the idle window.

Rebuild the snapshot when the code, models or tool versions change, and update `METIS_BURST_SNAPSHOT_ID`.

## Settings on the API host

| Variable | Default | Notes |
| --- | --- | --- |
| `METIS_BURST_MODE` | `off` | `off`, `static` (a worker you keep running, for tests) or `hetzner`. |
| `METIS_BURST_SECRET` | none | 32+ characters, shared with the worker. |
| `METIS_BURST_HCLOUD_TOKEN`, `METIS_BURST_SNAPSHOT_ID` | none | Required for `hetzner`. |
| `METIS_BURST_SERVER_TYPE` | `cpx41` | Worker size. |
| `METIS_BURST_LOCATION` | `nbg1` | Keep the snapshot and the server in one location. |
| `METIS_BURST_FIREWALL_ID` | none | Strongly recommended. |
| `METIS_BURST_CA_FILE`, `METIS_BURST_TLS_NAME` | none, `metis-worker` | Pin the worker certificate. |
| `METIS_BURST_IDLE_S` | 600 | Stop after this long with no job. |
| `METIS_BURST_BOOT_S` | 240 | Give up and delete a worker that is not healthy by then. |
| `METIS_BURST_MAX_UPTIME_S` | 21600 | Hard cap on one boot. |
| `METIS_BURST_MAX_BOOTS_PER_DAY` | 12 | Jobs fail with a clear message when reached. |
| `METIS_BURST_STATE_DIR` | temp dir | Keep the boot counter on a persistent volume (mount one into the app container). |

The certificate file for `METIS_BURST_CA_FILE` must be mounted into the app container read-only, like the invite file.

## Operating it

- A job that cannot get a worker fails with "compute unavailable" and can be resubmitted. Nothing else is affected.
- Servers labelled `metis-burst=1` that this app did not start are deleted before each boot. If you see one in the Hetzner
  console that you want to keep, remove the label first.
- If the API host crashes with a worker running, the worker is deleted at the next boot or by the uptime cap.
