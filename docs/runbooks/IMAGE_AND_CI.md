# Runbook: the CPU image and its CI (Wave 9)

Status: **authored without a docker daemon.** The dev machine has no docker, podman, trivy or syft, so nothing below
that concerns a build has been run. Section 6 lists exactly what is unverified. The first run of
`.github/workflows/image.yml` is the first real build.

## 1. What the image contains

`deploy/Dockerfile` has three stages and produces one image, run by `app`, `migrate` and `maintenance` in compose.

| Stage | Base (exact tag) | Purpose |
|---|---|---|
| `tools` | `mambaorg/micromamba:2.10.0-debian13-slim` | Creates `/opt/tools` from `deploy/tools-environment.yml` (conda-forge): Python 3.12 (pinned), AmberTools 26.0 (`tleap`, `antechamber`, `sqm`, `parmchk2`, `packmol-memgen`, `memembed`), GROMACS 2026.3 (`gmx`), fpocket 4.2.3. |
| `build` | `python:3.12.8-slim-bookworm` | Adds `build-essential` (ParmEd is compiled from source; this stage only) and creates `/opt/venv`: torch 2.15.0 from the PyTorch CPU index first, then `requirements.txt` (API, RDKit wheel, numpy 2.5.4, pdb2pqr, propka), `requirements-md.txt` (gemmi, parmed, MDAnalysis, matplotlib), `admet/requirements.txt` (without its test-only pytest) and `deploy/requirements-admet-cpu.txt` (chemprop 2.3.1, lightning 2.6.6). |
| runtime | `python:3.12.8-slim-bookworm` | Copies `/opt/venv` and `/opt/tools`, adds `libgomp1`, `libx11-6`, `libxext6`, `libxrender1` and `libexpat1` only (the last four are linked by RDKit's drawing module and chemprop's `cuik_molmaker`), runs as uid/gid 10001. No compiler, no pip cache, no `leadstudio/`, no secrets. |

How Metis finds the programs (checked in code):
- `backend/mdprep/tools.py` looks for `gmx`/`gmx_mpi`, `tleap`, `antechamber`, `pdb2pqr` with `shutil.which` on `PATH` plus the interpreter's bin directory. `backend/mdprep/runner.py` passes `PATH`, `AMBERHOME`, `GMXLIB`, `METIS_PDB2PQR` to the worker. `backend/mdprep/membrane.py` derives `AMBERHOME` from the resolved `tleap` path if unset; `packmol-memgen` is also looked up on `PATH`.
- `backend/dockprep/pockets.py` uses `METIS_FPOCKET` if it names a file, else `fpocket` on `PATH`. `backend/dockprep/protein.py` uses `METIS_PDB2PQR`, else `pdb2pqr` next to the interpreter (the pip install in the venv).
- The image sets `AMBERHOME=/opt/tools` and `METIS_FPOCKET=/opt/tools/bin/fpocket`, and puts the real `/opt/tools/bin` after `/opt/venv/bin` on `PATH`. An earlier version put symlinks to seven programs in `/opt/metis-tools/bin`; that was wrong for two reasons, both found by running the programs in a rehearsal rather than looking them up: AmberTools' wrapper scripts (`tleap`, `antechamber`, `parmchk2`) derive `AMBERHOME` from `$0` without resolving symlinks, so a symlinked `tleap` could not find its data; and `memembed` was not in the list, though the membrane flow needs it. The venv comes first, so the conda python in `/opt/tools/bin` never shadows `/opt/venv/bin/python`; the `RUN test ...` line in the Dockerfile fails the build if that, or the location of any program, is not as expected.

## 2. Design choices and reasons

1. **One image, not two (app + tools).** The MD prep worker is a subprocess of the API process (`runner.py` runs `python -I worker.py`) that writes into the `mdjobs` volume, and docking prep calls `fpocket` inline. A separate tools image would need a job queue or RPC between containers that does not exist, and a second image to scan, patch and keep in version step. The cost is a larger image (estimated 4 to 6 GB, **unmeasured**; AmberTools is the bulk, torch CPU about 0.2 to 0.4 GB). The size is logged by CI (`Image size` step) so the first run gives the real number. Revisit if pull time on the host becomes a problem: the clean split would be an `md-worker` service built from the same Dockerfile with a different `--target`.
2. **Tools in their own conda prefix, never the app venv.** AmberTools' own conda python helpers pin `numpy<2`; Metis pins numpy 2.5.4. Both numpys coexist because the tools are separate programs. `/opt/tools/bin` is on `PATH` after `/opt/venv/bin`, so its conda `python` can never shadow `/opt/venv/bin/python` (the other conda programs it holds, such as `perl` and `openssl`, do come before the system ones; nothing in the image relies on those). `packmol-memgen` is a script whose shebang points at the tools env's own python.
3. **conda-forge via micromamba for AmberTools, GROMACS and fpocket** because Debian bookworm does not package AmberTools, and its GROMACS and fpocket are older. pdb2pqr and propka stay pip (already pinned in `requirements.txt`).
4. **torch CPU wheel installed first with `--index-url https://download.pytorch.org/whl/cpu`.** The following `pip install` sees torch already satisfied, so the CUDA wheels from PyPI are never pulled. The torch pin appears in the Dockerfile and in `deploy/requirements-admet-cpu.txt`; a test keeps the two equal.
5. **Pins.** Base images are exact tags (digests would need a registry the dev machine cannot reach; add `@sha256:` pins in CI or by hand after the first build, and consider Renovate/Dependabot for the tags). Python packages are `==`. conda packages are exact versions in the yml but their transitive dependencies are solved at build time (no lock file); generate one (`micromamba env export --explicit`) after the first good build and commit it if reproducibility matters.
6. **Read-only root.** All writes go to `/tmp` (tmpfs), `/var/lib/metis/cache`, `/var/lib/metis/md` (volumes). tleap, antechamber and sqm write in their working directory, which is the MD job folder; `HOME` is not needed.

## 3. CI (`.github/workflows/image.yml`; `ci.yml` is unchanged)

- `audit`: `pip-audit` on `requirements.txt`, `admet/requirements.txt`, `requirements-md.txt`, and (against the CPU index) `deploy/requirements-admet-cpu.txt`. The existing `ci.yml` already audits the first two.
- `build-scan-smoke`: `docker build`; Trivy image scan (HIGH/CRITICAL, fixable only, fails the job); CycloneDX SBOM from Trivy uploaded as artifact `metis-app-sbom-cyclonedx` (90 days); a tools check inside the container (uid 10001, no `/app/leadstudio`, all executables resolve, `torch.version.cuda is None`, chemprop imports); a smoke test that starts the container read-only with all capabilities dropped and dummy `METIS_*` values and polls `/health`.
- Every job has `permissions: contents: read`; there is no push, no `packages: write`, no `id-token`, no secrets. The smoke values are dummy and visible in the workflow on purpose.
- Actions are pinned to full commit SHAs. Verified from the action repositories through the GitHub API on 2026-12-03: `actions/upload-artifact` v7.0.2 is `cf430e030ddbb5b0abf93d22962f4752f3646cd9`; `aquasecurity/trivy-action` v0.36.0 is `ed142fd0673e97e23eac54620cfb913e5ce36c25` (tag object `a9c7b0f0...` resolves to it). `actions/checkout` and `actions/setup-python` reuse the SHAs already in `ci.yml` (`v4`, `v5` comments). Note that newer majors exist (checkout v7, setup-python v7); bump deliberately, not here.
- The Trivy and SBOM steps both use the Trivy action, so no extra download of syft is needed. If you prefer syft, swap the SBOM step for `anchore/sbom-action` (pin its SHA first).

## 4. Compose changes needed (not made here; another worker owns `deploy/docker-compose.yml`)

Required for correctness of the new features:
1. **Resources for `app`.** `mem_limit: 2g` / `memswap_limit: 2g` / `cpus: 2.0` / `pids_limit: 256` were sized for the API alone. MD prep children default to `METIS_MD_MEM` = 8 GiB address-space limit (`backend/mdprep/worker.py`), GROMACS and sqm are multi-threaded, and chemprop inference loads torch (about 0.5 GB resident). Set, as a starting point, `mem_limit`/`memswap_limit` 6g to 8g, `pids_limit` 512 and `cpus` equal to the host's spare cores, then adjust from measurement.
2. **`tmpfs: [/tmp]`** may need a size (for example `/tmp:size=1g`) because AM1-BCC (sqm) and pdb2pqr use temp files; unmeasured.
3. **`METIS_FPOCKET` / `METIS_PDB2PQR` defaults**: compose now defaults `METIS_FPOCKET` to `/opt/tools/bin/fpocket` and `METIS_PDB2PQR` to `/opt/venv/bin/pdb2pqr`.
4. **Allow-list MD switches if wanted.** `METIS_MD_RUN`, `METIS_MD_MAX_RUNS`, `METIS_MD_FSIZE`, `METIS_MD_MEM` (read in `backend/mdprep/`) are not in the app's environment list; they stay at code defaults. Add them only after `docs/OPERATIONS.md` documents them (a wave 4 test requires every documented setting to be allow-listed).
5. **Build once, share.** `migrate`, `app` and `maintenance` each have `build:`; with a 4 to 6 GB image give `app` `image: metis-app:${METIS_IMAGE_TAG:-local}` plus `build:`, and give the other two only `image: metis-app:${METIS_IMAGE_TAG:-local}` so a single build is used. `maintenance` and `migrate` get the large image but never start the tools.
6. No new volumes are needed. `AMBERHOME` and `PATH` come from the image; do not allow-list them in compose.

## 5. How to build and check locally (needs docker)

```
docker build -f deploy/Dockerfile -t metis-app:local .
docker image ls metis-app:local
docker run --rm --entrypoint sh metis-app:local -c 'tleap -h | head -3; gmx --version | head -3; fpocket -h | head -3; python -c "import torch, chemprop; print(torch.__version__, torch.version.cuda)"'
```

## 6. UNVERIFIED (everything that needs a real docker build or CI)

- That the image builds at all: the micromamba solve of `ambertools=26.0`, `gromacs=2026.3`, `fpocket=4.2.3` together (versions are the conda-forge latest per the Anaconda API; compatibility of the three in one env is not tested; the solver may pick an mpi GROMACS build), the `pip` solve of numpy 2.5.4 with chemprop 2.3.1, MDAnalysis 2.11.0, parmed 4.3.1, matplotlib 3.11.2 and torch 2.15.0, and the CPU index having `torch==2.15.0` for linux/amd64 and Python 3.12 (pip on this machine listed it for the index, which is not the same thing).
- That conda-built binaries copied from a debian13 stage run on bookworm-slim with only `libgomp1` added (`deploy/smoke-tools.sh`, run by CI, now runs `tleap`, `antechamber` with `sqm`, `parmchk2` and `packmol-memgen` for real), that `gmx` finds its topology library by its own path (set `GMXLIB` if not), and that `/opt/tools` works at the same path it was built at (it is copied to the same path on purpose).
- That the `find ... -name '*.a' -delete` and removal of `/opt/tools/pkgs`, `include` do not remove anything the programs need.
- Image size, build time, Trivy findings (expect HIGH/CRITICAL fixable hits in the conda env's bundled libraries; decide per finding, and add a reviewed `.trivyignore` rather than disabling the gate), SBOM contents, and the smoke test (including that the app starts with the dummy values and no reachable database, which `/health` is meant to allow but has not been run here).
- Every workflow step as a whole: it was linted only by YAML parsing and by the static tests in `tests/foundation/test_image_ci.py`.

## 7. Owner decisions

- **chemprop and torch versions.** No document in the repo records what the Lambda training environment used (`admet/README.md` says only "chemprop", v2). The pins `chemprop==2.3.1`, `lightning==2.6.6`, `torch==2.15.0` are the latest available, not known to match the trained models. State dicts are loaded with `torch.load(weights_only=True)` in `admet/train/chemprop_member.py`; if the models were trained on other versions, run the real inference check and set the pins (in `deploy/requirements-admet-cpu.txt` and the Dockerfile torch line) to the training versions. Also note `admet/requirements.txt` still lacks chemprop, which is correct only because it is installed from `deploy/requirements-admet-cpu.txt` for the image.
- **Licences.** `requirements-md.txt` now ships in the image. `docs/LICENSES.md` still lists these as pending; MDAnalysis is GPL-3.0 and the conda packages (AmberTools has mixed licences including non-commercial components for some programs, GROMACS LGPL, fpocket GPL/MIT mix) need a recorded decision before an invite-only preview that is not purely internal. Update `docs/LICENSES.md` once decided.
- **Image size versus a split.** Accept one large image, or later split the MD tools into a worker service (section 2.1).
- **Digest pins and a conda lock file** (section 2.5).
