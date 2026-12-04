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
COPY requirements.txt requirements-md.txt ./
COPY ml/requirements.txt ./ml-requirements.txt
COPY deploy/requirements-ml-cpu.txt ./
# ml/requirements.txt (scikit-learn, scipy, PyYAML; joblib comes with scikit-learn) is required by the model
# registry. Its test-only `pytest` pin is filtered out so no dev tooling ships in the image.
# torch comes first, CPU-only, from the PyTorch CPU index; the second install then finds it already satisfied.
RUN grep -v '^pytest' ml-requirements.txt > ml-runtime.txt \
    && python -m venv /opt/venv \
    && /opt/venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0 \
    && /opt/venv/bin/pip install -r requirements.txt -r requirements-md.txt -r ml-runtime.txt -r requirements-ml-cpu.txt

# Stage 3: runtime.
FROM python:3.12.8-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/venv/bin:/opt/metis-tools/bin:$PATH METIS_ENV=production STUDIO_CACHE_DIR=/var/lib/metis/cache \
    AMBERHOME=/opt/tools METIS_FPOCKET=/opt/metis-tools/bin/fpocket
# libgomp1: OpenMP runtime for GROMACS/sqm/torch. Nothing else is installed with apt; no compilers in this stage.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 metis && useradd --system --uid 10001 --gid metis --no-create-home --shell /usr/sbin/nologin metis
COPY --from=build /opt/venv /opt/venv
COPY --from=tools /opt/tools /opt/tools
# Only the programs Metis calls are put on PATH (tools/bin also holds a conda python that must never shadow the app's).
# AMBERHOME=/opt/tools lets antechamber find its helpers (sqm, atomtype, ...); tleap's data is found through AMBERHOME too.
RUN mkdir -p /opt/metis-tools/bin \
    && for t in tleap antechamber sqm parmchk2 packmol-memgen gmx fpocket; do ln -s /opt/tools/bin/$t /opt/metis-tools/bin/$t; done \
    && test -x /opt/tools/bin/gmx
WORKDIR /app
COPY --chown=root:root backend/ /app/backend/
COPY --chown=root:root ml/ /app/ml/
# qsarkit/ (the vendored QSAR toolkit, MIT, with its LICENSE) is imported by backend/qsar's worker child interpreters.
COPY --chown=root:root qsarkit/ /app/qsarkit/
# leadstudio/ is deliberately NOT copied: Lead Studio is not part of the deployed preview (backend.main skips it on ImportError).
# The exports module reads docs/legal/DISCLAIMER.md at runtime (fails closed without it).
COPY --chown=root:root docs/legal/ /app/docs/legal/
COPY --chown=root:root deploy/uvicorn_log_config.json /app/uvicorn_log_config.json
# Writable cache, MD prep and QSAR job folders for the read-only root filesystem (compose mounts a volume at each); initial ownership is copied to the volume.
RUN mkdir -p /var/lib/metis/cache /var/lib/metis/md /var/lib/metis/qsar && chown 10001:10001 /var/lib/metis/cache /var/lib/metis/md /var/lib/metis/qsar
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"]
# No secrets in the image: everything arrives through METIS_* environment variables at runtime.
# Access log is disabled (it prints query strings); remaining uvicorn logs go through the redaction filter.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--log-config", "/app/uvicorn_log_config.json"]
