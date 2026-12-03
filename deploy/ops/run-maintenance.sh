#!/bin/sh
# One-shot maintenance run with an alert on failure. Cron example (hourly), see docs/runbooks/DEPLOY.md section 9:
#   17 * * * *  /srv/metis/deploy/ops/run-maintenance.sh >>/var/log/metis-maintenance.log 2>&1
# It runs `python -m backend.maintenance` once in a throwaway container of the compose `maintenance` service and, on a
# non-zero exit (1 = a purge step failed, 2 = cannot start), sends an alert through the monitor's channel(s)
# (METIS_ALERT_WEBHOOK_URL / SMTP in deploy/.env) and exits with the same code. The always-on `maintenance` loop service
# is also alerted on through its status file (docs/runbooks/DEPLOY.md section 9); to use this script instead, run `docker compose stop maintenance`
# and keep the container stopped (or start the stack with `--scale maintenance=0`).
# Overrides: METIS_COMPOSE (default: docker compose -f <repo>/deploy/docker-compose.yml --env-file <repo>/deploy/.env).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
compose="${METIS_COMPOSE:-docker compose -f $repo/deploy/docker-compose.yml --env-file $repo/deploy/.env}"

rc=0
# shellcheck disable=SC2086  # $compose is intentionally split into words
$compose run --rm --no-deps maintenance python -m backend.maintenance || rc=$?

if [ "$rc" -ne 0 ]; then
    echo "maintenance run FAILED with exit code $rc" >&2
    # shellcheck disable=SC2086
    $compose run --rm --no-deps monitor python3 /opt/metis-ops/ops/healthcheck.py alert \
        --subject "[metis] CRIT: maintenance runner failed" \
        --message "python -m backend.maintenance exited with code $rc (1 = a purge step failed, 2 = cannot start). Check: docker compose logs maintenance" \
        || echo "could not deliver the alert (is an alert channel configured?)" >&2
fi
exit "$rc"
