# syntax=docker/dockerfile:1
# Operator image: backups (metis_backup.py), the monitor (healthcheck.py) and the deletion drill (deletion_drill.py).
# Build context is deploy/ (see docker-compose.yml). Same base as the database so pg_dump/pg_restore match the server major
# version. Nothing here is built or run in the authoring environment: UNVERIFIED until the first `docker compose build`.
FROM postgres:16.6-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-psycopg python3-bcrypt age tar gzip ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10002 metisops \
    && useradd --system --uid 10002 --gid metisops --no-create-home --shell /usr/sbin/nologin metisops \
    && mkdir -p /backups /opt/metis-ops \
    && chown 10002:10002 /backups
COPY backup/metis_backup.py /opt/metis-ops/backup/metis_backup.py
COPY ops/healthcheck.py ops/deletion_drill.py /opt/metis-ops/ops/
COPY uvicorn_log_config.json /opt/metis-ops/uvicorn_log_config.json
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10002:10002
WORKDIR /opt/metis-ops
# No secrets in the image; the backup role URL and the PUBLIC encryption key arrive as environment variables at run time.
ENTRYPOINT []
CMD ["python3", "/opt/metis-ops/backup/metis_backup.py", "backup"]
