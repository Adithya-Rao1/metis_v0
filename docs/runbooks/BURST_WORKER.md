# Burst worker runbook

The API host stays small. Heavy work (model predictions, and the MD `prepare`, `analyze` and `viewer` steps) runs on a
bigger Hetzner server that is created when a job arrives and deleted after `METIS_BURST_IDLE_S` (default 10 minutes).
Design and threat model: `docs/BURST_COMPUTE.md`.

Runs on the worker: model predictions; MD `prepare`, `analyze` and `viewer`; docking prep (ligand, protein, sites); QSAR
training and QSAR predictions. Stays on the API host: MD `inspect`, structure depictions (small and frequent), the
optional local GROMACS run (`METIS_MD_RUN`, off by default), and the ChEMBL download.

- **MD prep needs the user's own input; the worker never fetches from RCSB.** `METIS_DOCKPREP_FETCH` is off on the worker (the
  unit does not set it, and nothing forwards it from the API host), so a PDB code alone fails with `fetch_disabled`. The user must
  upload the structure file and, when a ligand is simulated, give its SMILES (`ligand_smiles`). Without a SMILES the worker tries
  to read the ligand's definition from RCSB and fails with `fetch_disabled`. There is no separate ligand-structure upload.
  Proved on a real CPX42 on 2026-12-17: 1M17 chain A with ligand AQ4 and its SMILES prepared in about 70 s with fetching off.
  Do not turn fetching on to work around this: it would let the worker call out to the internet.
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
   `METIS_BURST_FIREWALL_ID`. It is required: in `hetzner` mode the API host refuses to start without it, so a worker can never
   be launched with port 8443 open to the internet (requests are signed, but that is a second layer, not the first).
4. Generate `METIS_BURST_SECRET` (at least 32 characters, `openssl rand -hex 32`). The same value goes in the API host's
   `.env`; it reaches the worker through cloud-init at boot.
5. Set a **spending limit alert** in Hetzner. The app also caps boots (`METIS_BURST_MAX_BOOTS_PER_DAY`, default 12) and one
   boot's life (`METIS_BURST_MAX_UPTIME_S`, default 6 h).
6. Review the privacy wording about a second server with counsel (jobs are sent to it and deleted when each finishes).

## Build the snapshot (on a throwaway Hetzner server, same location and type as production)

Use the server type you will run in production. A snapshot only restores onto types with at least its disk size, so build
on the smallest type you will ever use. The default is `cpx42` (8 vCPU, 16 GB RAM); `cpx41` is not offered in `nbg1`.
The worker's limits (two MD or QSAR jobs at up to 8 GiB and 6 GiB, two docking-prep jobs at 3 GiB) need 16 GB.

Layout (fixed; the unit file, the scripts and the tests depend on it):

| Path | What |
| --- | --- |
| `/opt/metis` | code (`backend`, `admet`, `qsarkit`, `docs/legal`), **root:root**; the worker can read and run it, never change it |
| `/opt/metis/venv` | Python 3.12 environment (the system Python of Ubuntu 24.04, 3.12.3) |
| `/opt/metis/mdenv` | micromamba prefix with Python 3.12, AmberTools and fpocket, from the explicit lock `deploy/burst/tools-environment.lock` |
| `/var/lib/metis-worker` | job folders, owned by `metis`, mode 0700 |
| `/etc/metis/worker-key.pem` | TLS private key, `metis:metis` 0600 |
| `/etc/metis/worker-cert.pem` | TLS certificate, `root:root` 0644 (the `/etc/metis` folder is `root:metis` 0750) |
| `/etc/metis-burst.env` | the shared secret; written by cloud-init at boot, **not** in the snapshot |

There is no `tools-bin` folder. The unit's `PATH` is `/opt/metis/venv/bin:/opt/metis/mdenv/bin:/usr/bin:/bin` with
`AMBERHOME=/opt/metis/mdenv`: the real conda `bin` directory, after the venv so the conda python never shadows the venv's.
AmberTools' wrapper scripts (`tleap`, `antechamber`, `parmchk2`) compute `AMBERHOME` from their own path without resolving
symlinks, so symlinks to them do not work.

1. Create the server (Ubuntu 24.04) and put a checkout of the release you are deploying on it. Nothing in this procedure
   needs the Hetzner token, and no secret may be on this server.
2. Run `sudo bash deploy/burst/install-worker.sh`. It applies pending OS updates, installs `python3-venv python3-dev
   build-essential libgomp1 libx11-6 libxext6 libxrender1 libexpat1` (the last four are linked by RDKit's drawing module and
   chemprop's `cuik_molmaker`; ParmEd has no wheel for Python 3.12 and is compiled from source, so it needs the compiler and
   headers), creates user `metis` and the folders, copies the code, builds the venv (torch from the PyTorch CPU index, then the
   same four requirements files as the API image, held to `deploy/burst/pip-constraints.txt`, then `pip check`), builds
   `/opt/metis/mdenv` from the explicit lock with a micromamba whose checksum it verifies and then deletes, installs the unit
   **without enabling it**, and turns off unattended upgrades (below). There is no GROMACS: prep only writes GROMACS input
   files, and `gmx` is used only by the local simulation, which never runs on the worker.
3. Run `sh deploy/burst/make-worker-cert.sh`. It makes a 3072-bit RSA self-signed certificate for the fixed name `metis-worker`
   (valid 10 years) with `basicConstraints=critical,CA:TRUE`, `keyUsage=digitalSignature,keyEncipherment`,
   `extendedKeyUsage=serverAuth`, so it works as a single-certificate trust anchor under strict X.509 verification. Copy
   **`worker-cert.pem` only** to the API host's `deploy/burst-ca/` folder (compose mounts that one file read-only, and the app refuses to start if it holds anything but certificates; set
   `METIS_BURST_CA_FILE=/etc/metis/burst/worker-cert.pem`). The one key is generated here and baked into the snapshot, so every
   worker made from it shares it: anyone who can read the snapshot has it. Requests are still HMAC-signed. The key never goes
   in the repository, in `deploy/.env`, in `/etc/metis-burst.env`, or in the cloud-init user data. Replace it by rebuilding.
4. Copy the model bundles (`manifest.json` and `artifacts/` for logd, ksol, mppb) to `/opt/metis/admet/registry/`, owned by root.
   **The worker's manifest must be the one the API host publishes** (the API host's copy goes in `deploy/registry/`): the API
   host refuses any answer whose model version differs (`model_mismatch`), so rebuild the snapshot whenever the manifest
   changes. Compare `sha256sum manifest.json` on both hosts, or let the verifier do it: step 6 takes the API host's hash with
   `--manifest-sha256`.
5. Run `bash deploy/burst/verify-worker.sh`. It reads `PATH`, `AMBERHOME` and `METIS_FPOCKET` from the installed unit and runs
   every program with them as user `metis` under `env -i`, checks file ownership and modes, the certificate, the imports,
   `pip check`, and (when the manifest is there) that it is a root-owned regular file the worker cannot change, that it lists at least one
   complete model entry, and hash validation of every bundle through the repo loader. It must end with
   `ALL CHECKS PASSED`.
6. Remove everything that must not be copied into every worker: `rm -rf /root/.ssh` (the whole folder, not just `authorized_keys`) and any other `.ssh` folder, plus any credentials file
   (`.netrc`, `.git-credentials`, `.pgpass`, `.aws`, `.docker/config.json`, `.config/hcloud` ...) in a home folder; any other
   `authorized_keys` (workers are created without SSH keys, so a snapshot that carries one would let that key into every
   worker; debug through the Hetzner console), shell histories (`/root/.bash_history`, `.lesshst`, `.viminfo`), apt and pip
   caches (`apt-get clean`), logs, `/tmp`, the checkout, and the job folder. Make sure there is no Hetzner token, HMAC secret
   or `/etc/metis-burst.env`. Then `cloud-init clean --logs`, `truncate -s 0 /etc/machine-id`, and run
   `bash deploy/burst/verify-worker.sh --final --manifest-sha256 <sha256sum of deploy/registry/manifest.json on the API host>`.
   `--final` **requires the models**: a missing, malformed or empty manifest, a bundle that fails hash validation, or a manifest
   whose sha256 differs from the one you pass fails the run, so a snapshot without the models, or with the wrong ones, cannot pass
   (without `--final` a missing manifest is only noted). It checks all of this and, with everything else, that the key is exactly `metis:metis` 0600, the certificate `root:root` 0644 and `/etc/metis` `root:metis` 0750, that both are regular files, that `/etc/metis` holds nothing besides them, that no `.ssh` folder or credentials file is left in any home folder, and that no private key (PEM, OpenSSH or PuTTY key, `.p12`/`.pfx`/`.jks`) exists anywhere under `/opt/metis`. Power off, take the snapshot, delete the server.
7. **Verify on the first real boot** (not covered by tests): the worker is `active` and `/health` answers within
   `METIS_BURST_BOOT_S`; `systemd-analyze critical-chain metis-worker` shows no wait on `cloud-final`; `cloud-init status` is
   `done`; `journalctl -u metis-worker` shows no `ConditionPathExists` skip. Create this test server by hand in the console
   from the snapshot, with your SSH key and the firewall, before trusting `hetzner` mode.
8. Test: set `METIS_BURST_MODE=hetzner` on a staging API and run one prediction and one MD prep. Check in the Hetzner console
   that the server appears and is deleted after the idle window.

The unit file is installed but **not enabled**, and `/etc/metis-burst.env` does not exist in the snapshot. At each boot
cloud-init writes that file and runs `systemctl enable --now --no-block metis-worker`; the unit has
`ConditionPathExists=/etc/metis-burst.env`, so it cannot start before then. Never order the unit `After=cloud-final.service`:
runcmd runs inside that service, so the start would wait for the command that waits for it (the boot never finishes).

## Rebuild and security updates

A snapshot never changes by itself, and that is deliberate: the installer switches off unattended upgrades
(`/etc/apt/apt.conf.d/20auto-upgrades` set to 0, the `apt-daily*` timers and `unattended-upgrades` masked), because a worker lives
for minutes and patches applied after boot would be lost and would slow the boot. The cost is that **an old snapshot is an
unpatched server**. So:

- **Rebuild at least monthly**, and within a few days of an Ubuntu security notice that affects a package the worker runs
  (kernel, OpenSSL, Python, glibc, systemd), and whenever the code, the models or the tool versions change. Put the date of
  the snapshot in its Hetzner description.
- **The procedure is the build above, from a fresh Ubuntu 24.04 server** (never from an old snapshot, so that nothing from an
  earlier build is carried over): steps 1 to 8, including the test boot. `install-worker.sh` runs `apt-get upgrade` first, so
  the new snapshot carries the current OS patches. It then installs the Python packages at the versions in
  `deploy/burst/pip-constraints.txt` and the tools in `deploy/burst/tools-environment.lock`.
- **Updating those two files is a separate, deliberate step** (they are the tested set; the rebuild does not move them).
  To take newer Python packages: build a scratch venv from the requirements files without the constraints, run the test
  suites (`tests/burst`, `tests/mdprep`, `tests/dockprep`, `tests/qsar`, `tests/admet`) and `pip-audit`, then replace
  `pip-constraints.txt` with the new `pip freeze`. To take newer tools: edit `tools-environment.yml`, create the environment
  with micromamba, run the tool checks (`verify-worker.sh`) and an MD prep, then replace the lock with
  `micromamba env export --explicit --md5 --prefix <env>`. Commit the two files with the change that needed them.
- After the new snapshot passes its test boot: set `METIS_BURST_SNAPSHOT_ID` to its id, restart the API, run one prediction
  and one MD prep, and delete the previous snapshot after a few days. Keep one earlier snapshot as the rollback.
- Because the TLS key is baked into the snapshot, a rebuild also makes a new key and certificate unless you copy the old pair in
  on purpose. Whichever you choose, the certificate in `deploy/burst-ca/` must be the one inside the snapshot in use, or the
  API host refuses the worker. Keep the previous snapshot's certificate until you delete that snapshot.

## Settings on the API host

| Variable | Default | Notes |
| --- | --- | --- |
| `METIS_BURST_MODE` | `off` | `off`, `static` (a worker you keep running, for tests) or `hetzner`. |
| `METIS_BURST_SECRET` | none | 32+ characters, shared with the worker. |
| `METIS_BURST_HCLOUD_TOKEN`, `METIS_BURST_SNAPSHOT_ID` | none | Required for `hetzner` (checked at startup; the snapshot id must be a number). Not needed for `static`. |
| `METIS_BURST_SERVER_TYPE` | `cpx42` | Worker size (8 vCPU, 16 GB). `cpx41` is not offered in `nbg1`. |
| `METIS_BURST_LOCATION` | `nbg1` | Keep the snapshot and the server in one location. |
| `METIS_BURST_FIREWALL_ID` | none | Required for `hetzner` (a positive number; attached to every worker at creation). Not used by `static`. |
| `METIS_BURST_CA_FILE` | none | The worker certificate. Required for `hetzner` (startup fails without a readable file); optional for `static`. |
| `METIS_BURST_TLS_NAME` | `metis-worker` in `hetzner` mode, none in `static` | The name the certificate is checked against (the worker is reached by IP). |
| `METIS_BURST_IDLE_S` | 600 | Stop after this long with no job. |
| `METIS_BURST_BOOT_S` | 240 | Give up and delete a worker that is not healthy by then. |
| `METIS_BURST_MAX_UPTIME_S` | 21600 | Hard cap on one boot. |
| `METIS_BURST_MAX_BOOTS_PER_DAY` | 12 | Jobs fail with a clear message when reached. |
| `METIS_BURST_STATE_DIR` | temp dir (`/var/lib/metis/burst` in compose) | The boot counter. Compose mounts the `burststate` volume there, so a restart does not reset the daily cap. |
| `METIS_REGISTRY_DIR` | the code's `admet/registry` folder (`/etc/metis/registry` in compose) | The folder holding `manifest.json` of the published models, no weights. `hetzner` mode refuses to start without a manifest that lists models. |

Compose mounts three things into the app container (the root filesystem is read-only): `deploy/burst-ca/worker-cert.pem` at `/etc/metis/burst/worker-cert.pem` (the
public certificate, one file, read-only; `up` fails if the file is missing, and a private key in it stops the app at startup), `deploy/registry/` at `/etc/metis/registry` (the manifest, read-only) and the `burststate` volume.

## Operating it

- A job that cannot get a worker fails with "compute unavailable" and can be resubmitted. Nothing else is affected.
- Servers labelled `metis-burst=1` that this app did not start are deleted before each boot. If you see one in the Hetzner
  console that you want to keep, remove the label first.
- If the API host crashes with a worker running, the worker is deleted at the next boot or by the uptime cap.
