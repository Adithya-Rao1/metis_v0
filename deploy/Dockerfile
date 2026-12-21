# syntax=docker/dockerfile:1
# One image, three build stages (tools, build, runtime). See docs/runbooks/IMAGE_AND_CI.md for the design and what is unverified.

# Stage 1: AmberTools + GROMACS + fpocket from conda-forge, in their own prefix (not the app venv: AmberTools pins numpy<2).
FROM mambaorg/micromamba:2.10.0-debian13-slim AS tools
USER root
COPY deploy/tools-environment.yml /tmp/tools-environment.yml
RUN micromamba create --yes --prefix /opt/tools --file /tmp/tools-environment.yml \
    && micromamba clean --all --yes \
    && find /opt/tools -name '__pycache__' -type d -prune -exec rm -rf {} + \
    && find /opt/tools -name '*.a' -delete \
    && rm -rf /opt/tools/pkgs /opt/tools/include

# Stage 2: Python virtualenv (no build tools reach the final stage).
FROM python:3.12.8-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /w
# ParmEd (requirements-md.txt) has no wheel for this Python and is built from source with a C++ compiler. The compiler lives
# in this stage only; the runtime stage below has none.
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-md.txt ./
COPY admet/requirements.txt ./admet-requirements.txt
COPY deploy/requirements-admet-cpu.txt ./
# admet/requirements.txt (scikit-learn, scipy, PyYAML; joblib comes with scikit-learn) is required by the model
# registry. Its test-only `pytest` pin is filtered out so no dev tooling ships in the image.
# torch comes first, CPU-only, from the PyTorch CPU index; the second install then finds it already satisfied.
RUN grep -v '^pytest' admet-requirements.txt > admet-runtime.txt \
    && python -m venv /opt/venv \
    && /opt/venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0 \
    && /opt/venv/bin/pip install -r requirements.txt -r requirements-md.txt -r admet-runtime.txt -r requirements-admet-cpu.txt

# Stage 3: runtime.
FROM python:3.12.8-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/venv/bin:/opt/tools/bin:$PATH METIS_ENV=production STUDIO_CACHE_DIR=/var/lib/metis/cache \
    AMBERHOME=/opt/tools METIS_FPOCKET=/opt/tools/bin/fpocket
# libgomp1: OpenMP runtime for GROMACS/sqm/torch. libx11-6, libxext6, libxrender1, libexpat1: the RDKit wheel's drawing module
# (rdMolDraw2D, used for depictions) and chemprop's cuik_molmaker link against them and the slim base has none, so
# `import chemprop` failed without them. Nothing else is installed with apt; no compilers in this stage.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libx11-6 libxext6 libxrender1 libexpat1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 metis && useradd --system --uid 10001 --gid metis --no-create-home --shell /usr/sbin/nologin metis
COPY --from=build /opt/venv /opt/venv
COPY --from=tools /opt/tools /opt/tools
# The tools' real bin directory is on PATH, after the venv. It must be the real directory, not symlinks to it: AmberTools'
# wrapper scripts (tleap, antechamber, parmchk2) derive AMBERHOME from their own path without resolving symlinks, so a
# symlinked tleap looked for its data under the symlink directory and failed. The venv comes first, so the conda python in
# /opt/tools/bin never shadows /opt/venv/bin/python. AMBERHOME=/opt/tools is set as well, for the programs that read it.
RUN test "$(command -v python)" = /opt/venv/bin/python \
    && for t in tleap antechamber sqm parmchk2 packmol-memgen memembed gmx fpocket; do test "$(command -v $t)" = /opt/tools/bin/$t || exit 1; done
WORKDIR /app
COPY --chown=root:root backend/ /app/backend/
COPY --chown=root:root admet/ /app/admet/
# qsarkit/ (the vendored QSAR toolkit, MIT, with its LICENSE) is imported by backend/qsar's worker child interpreters.
COPY --chown=root:root qsarkit/ /app/qsarkit/
# leadstudio/ is deliberately NOT copied: Lead Studio is not part of the deployed preview (backend.main skips it on ImportError).
# The exports module reads docs/legal/DISCLAIMER.md at runtime (fails closed without it).
COPY --chown=root:root docs/legal/ /app/docs/legal/
COPY --chown=root:root deploy/uvicorn_log_config.json /app/uvicorn_log_config.json
# Writable cache, MD prep, QSAR job and burst state folders for the read-only root filesystem (compose mounts a volume at each); initial ownership is copied to the volume.
RUN mkdir -p /var/lib/metis/cache /var/lib/metis/md /var/lib/metis/qsar /var/lib/metis/burst \
    && chown 10001:10001 /var/lib/metis/cache /var/lib/metis/md /var/lib/metis/qsar /var/lib/metis/burst
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"]
# No secrets in the image: everything arrives through METIS_* environment variables at runtime.
# Access log is disabled (it prints query strings); remaining uvicorn logs go through the redaction filter.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--log-config", "/app/uvicorn_log_config.json"]
