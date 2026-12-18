# syntax=docker/dockerfile:1
# Operator image: backups (metis_backup.py), the monitor (healthcheck.py) and the deletion drill (deletion_drill.py).
# Build context is deploy/ (see docker-compose.yml). Same base as the database so pg_dump/pg_restore match the server major
# version. The age install below was built and round-trip tested; the rest is UNVERIFIED until the first `docker compose build`.
FROM postgres:16.6-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-psycopg python3-bcrypt tar gzip ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10002 metisops \
    && useradd --system --uid 10002 --gid metisops --no-create-home --shell /usr/sbin/nologin metisops \
    && mkdir -p /backups /opt/metis-ops \
    && chown 10002:10002 /backups
# age 1.4.0, pinned. Debian bookworm ships age 1.1.1, which cannot encrypt to or decrypt with post-quantum (age1pq1...) keys; those
# need age 1.3.0 or newer. The tarball is the official release asset. BuildKit refuses it unless it hashes to the value below: the
# SHA-256 that GitHub publishes for the asset, also checked against the age project's Sigsum proof
# (sigsum-verify -k age-sigsum-key.pub -P sigsum-generic-2025-1, see https://github.com/FiloSottile/age/blob/v1.4.0/SIGSUM.md).
# Backup and restore both run `age` from this image, so both use this version. amd64 only, like the hosts.
ADD --checksum=sha256:63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd \
    https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-linux-amd64.tar.gz /tmp/age.tar.gz
RUN test "$(dpkg --print-architecture)" = amd64 \
    && tar -xzf /tmp/age.tar.gz -C /usr/local/bin --strip-components=1 age/age age/age-keygen \
    && rm /tmp/age.tar.gz \
    && test "$(age --version)" = v1.4.0 && test "$(command -v age)" = /usr/local/bin/age
COPY backup/metis_backup.py /opt/metis-ops/backup/metis_backup.py
COPY ops/healthcheck.py ops/deletion_drill.py /opt/metis-ops/ops/
COPY uvicorn_log_config.json /opt/metis-ops/uvicorn_log_config.json
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10002:10002
WORKDIR /opt/metis-ops
# No secrets in the image; the backup role URL and the PUBLIC encryption key arrive as environment variables at run time.
ENTRYPOINT []
CMD ["python3", "/opt/metis-ops/backup/metis_backup.py", "backup"]
