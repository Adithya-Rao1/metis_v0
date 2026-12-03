#!/bin/sh
# Create or update the two login roles that deploy tooling owns (docs/DB_SCHEMA.md): run AFTER the first migration, as the
# schema owner/superuser, idempotent (safe to re-run; re-running also rotates the passwords).
#   metis_app_login  the application: member of metis_app, NOT superuser, NOT BYPASSRLS, no CREATEDB/CREATEROLE
#   metis_backup     backups only: pg_read_all_data + BYPASSRLS (forced row-level security would otherwise make pg_dump
#                    see no rows) + CREATEDB (scratch database for the restore check). It cannot write to any table.
# Passwords are read from the environment and handed to psql through a shell backtick (never on a command line):
#   METIS_APP_DB_PASSWORD, METIS_BACKUP_DB_PASSWORD
# Connection: the usual PG* variables, or METIS_ADMIN_DSN (a libpq URI). PSQL overrides the psql binary.
# In the stack (compose service `provision-roles`, passwords come from deploy/.env):
#   docker compose -f deploy/docker-compose.yml --env-file deploy/.env --profile ops run --rm provision-roles
set -eu

: "${METIS_APP_DB_PASSWORD:?set METIS_APP_DB_PASSWORD}"
: "${METIS_BACKUP_DB_PASSWORD:?set METIS_BACKUP_DB_PASSWORD}"
PSQL="${PSQL:-psql}"
export METIS_APP_DB_PASSWORD METIS_BACKUP_DB_PASSWORD

if [ -n "${METIS_ADMIN_DSN:-}" ]; then
    set -- "$METIS_ADMIN_DSN" "$@"
fi

"$PSQL" "$@" -X -q -v ON_ERROR_STOP=1 <<'SQL'
\set app_pw `printf %s "$METIS_APP_DB_PASSWORD"`
\set backup_pw `printf %s "$METIS_BACKUP_DB_PASSWORD"`
SELECT format('CREATE ROLE metis_app_login LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS IN ROLE metis_app PASSWORD %L', :'app_pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metis_app_login') \gexec
SELECT format('ALTER ROLE metis_app_login LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'app_pw') \gexec
SELECT format('CREATE ROLE metis_backup LOGIN NOSUPERUSER CREATEDB NOCREATEROLE BYPASSRLS IN ROLE pg_read_all_data PASSWORD %L', :'backup_pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metis_backup') \gexec
SELECT format('ALTER ROLE metis_backup LOGIN NOSUPERUSER CREATEDB NOCREATEROLE BYPASSRLS PASSWORD %L', :'backup_pw') \gexec
-- Refuse to finish if the result is not what the runbook promises.
DO $$
DECLARE bad text;
BEGIN
  SELECT string_agg(rolname, ',') INTO bad FROM pg_roles
   WHERE rolname IN ('metis_app_login', 'metis_backup') AND (rolsuper OR rolcreaterole OR NOT rolcanlogin);
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'role check failed: %', bad; END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metis_app_login' AND (rolbypassrls OR rolcreatedb)) THEN
    RAISE EXCEPTION 'metis_app_login must not bypass RLS or create databases';
  END IF;
  IF NOT pg_has_role('metis_app_login', 'metis_app', 'member') THEN
    RAISE EXCEPTION 'metis_app_login is not a member of metis_app';
  END IF;
END $$;
SQL
echo "roles ready: metis_app_login, metis_backup"
