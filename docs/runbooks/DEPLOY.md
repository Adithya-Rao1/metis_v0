# Deploy runbook (invite-only preview)

Audience: the owner or operator standing up the preview on a single CPU host with Docker Compose.
Companion files: `docs/runbooks/OWNER_INPUTS.md` (every value and decision you must supply), `docs/OPERATIONS.md`
(settings and application behaviour), `deploy/docker-compose.yml`, `deploy/Caddyfile`, `deploy/.env.example`.

## 1. Status: what has and has not been run

Written without a container runtime, a domain or a host. Honest split:

| Part | Status |
| --- | --- |
| `deploy/backup/metis_backup.py` (dump, restore verification, encryption with gpg, rotation, restore) | Run against a real Postgres (pgserver) in `tests/foundation/test_deploy_backup.py`, with real gpg. The `age` path was only run against a stand-in program: the real `age` command line is **UNVERIFIED**. |
| `deploy/ops/healthcheck.py`, `deploy/ops/deletion_drill.py`, `deploy/ops/provision-db-roles.sh`, `deploy/ops/run-maintenance.sh`, `deploy/postgres/gen-certs.sh` | Run locally (see the tests under `tests/foundation/test_deploy_*.py`). The drill ran against the real FastAPI app on a local port. |
| Postgres TLS (`hostssl`, `scram-sha-256`, `verify-full`) | **UNVERIFIED end to end.** The only Postgres available for testing was built without SSL. Certificates were verified with openssl and a real TLS handshake, `pg_hba.conf` was loaded by a real server and rejects plaintext logins, but a successful TLS login was never seen. |
| Caddy (`deploy/Caddyfile`), every compose service, volumes, networks, healthchecks, image build of `deploy/backup/Dockerfile` | **UNVERIFIED.** No Caddy binary and no container runtime. The Caddyfile and compose file are checked statically (headers equal `web/_headers`, body caps equal the app's). Run the validation in section 3 step 4 before anything else. |
| Mail delivery | Not part of this runbook; owned by the mailer work. Until a real mailer is wired, invited users cannot verify their address (`docs/OPERATIONS.md` section 1). |

Anything marked **[check]** below is a point where you must look at the real output rather than trust this document.

## 2. Prerequisites

- A Linux host with Docker Engine and the Compose v2 plugin, `git`, `python3` (for the local helper scripts) and `cron`.
  Sizing is the owner's call (`OWNER_INPUTS.md`). Compose defaults fit an 8 GB, 4 vCPU host with burst compute on (app 3 GiB / 3 CPUs, Postgres 1 GiB,
  and small caps on the rest; `METIS_APP_MEM` and friends in `deploy/.env.example`). Without burst the app needs more (a local MD prep may use 8 GiB, QSAR
  training 6 GiB). Other working figures from the code: an MD job folder can reach 4 GiB (`backend/mdprep/limits.py`), two MD jobs may run at once, jobs are kept 14 days.
  Plan disk as: system + images (~10 GiB) + database + backups + (2 running + a fortnight of finished jobs) x job size.
  A uploaded trajectory is at most 2 GiB. If the host has less than 50 GiB free, lower `METIS_BACKUP_MD_MODE` and watch the disk alert.
- A domain name you control and the ability to create an A (and AAAA if you use IPv6) record for the preview host name.
- Ports 80 and 443 (tcp, and 443/udp for HTTP/3) reachable from the internet. Port 80 is required for certificate issuance.
  Nothing else is published: not 8000, not Postgres or Redis.
- An age key pair (or a gpg key pair) for backups, created **off the server** (section 7.1).

## 3. First deploy, step by step

All commands run from the repository root on the host. `dc` is shorthand for
`docker compose -f deploy/docker-compose.yml --env-file deploy/.env`.

1. **DNS.** Create `A <METIS_DOMAIN> -> <host public IPv4>` (and `AAAA` for IPv6). Wait until `dig +short <METIS_DOMAIN>` shows it.
   Moving to a new primary name: also create `A` records for `METIS_WWW_DOMAIN` (redirects to the primary name) and keep the old name as `METIS_ALIAS_DOMAIN`, which serves the same site so its cookies, sessions and links keep working. Create the DNS records first and wait for them to resolve before recreating the proxy, or the certificate requests fail and retry. Set `METIS_PUBLIC_BASE_URL` to the new primary origin so mail links point at it. Rollback: restore the previous `METIS_DOMAIN` and `METIS_PUBLIC_BASE_URL`, unset the two optional names, and recreate the proxy and the app.
   If you will use a CDN or another proxy in front, read section 4.3 first.
2. **Code and static site.** Check out the release tag, then `scripts/build_web.sh` (writes `build/web`, leaves out Lead Studio).
   Re-run it on every release: the proxy serves that directory read-only.
3. **Environment.** `cp deploy/.env.example deploy/.env && chmod 600 deploy/.env`, then replace every `<set-me...>` value
   (`.env` is git-ignored; never commit it). Generate secrets on the host:
   `python3 -c "import secrets; print(secrets.token_urlsafe(64))"` for `METIS_SECRET_KEY` (64 bytes minimum), and
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` for each password. Passwords inside URLs must be percent-encoded
   (`token_urlsafe` output needs no encoding). Set `METIS_ENV=production`. Keep the invite list in `METIS_INVITE_ALLOWLIST`.
4. **Validate.** `dc config -q` must print nothing. Then **[check]**
   `dc run --rm --no-deps proxy caddy validate --config /etc/caddy/Caddyfile` must end with `Valid configuration`. For a first
   trial use `METIS_ACME_CA=https://acme-staging-v02.api.letsencrypt.org/directory` so a mistake does not burn production rate limits.
5. **Data tier and migrations.** `dc up -d pg-tls-init postgres redis` then wait for `dc ps` to show `postgres` healthy.
   `dc run --rm migrate` applies the schema (it also runs automatically before `app`). **[check]** it exits 0 and the log
   lists the applied files.
6. **Database roles.** `dc --profile ops run --rm provision-roles` creates `metis_app_login` (the app: not superuser, no
   BYPASSRLS, member of `metis_app`) and `metis_backup` (read-everything plus BYPASSRLS and CREATEDB, for backups only) with the
   passwords from `.env`, and refuses to finish if the roles are more privileged than promised. Re-running rotates the passwords.
   **[check]** TLS: from another container, a network login must use TLS and a plaintext one must be refused:

       dc --profile ops run --rm backup python3 -c "import psycopg,os; c=psycopg.connect(os.environ['METIS_BACKUP_DATABASE_URL']); print(c.execute('select ssl from pg_stat_ssl where pid = pg_backend_pid()').fetchone())"

   must print `(True,)`. Repeating it with `sslmode=disable` in the URL must fail with `pg_hba.conf rejects connection`.
7. **Everything else.** `dc up -d --build`. The proxy waits for the app to be healthy. **[check]** `dc ps` shows no restarting service.
   **Burst compute (do this before the first invite, so no heavy job ever runs on this host).** Follow `docs/runbooks/BURST_WORKER.md`
   (Hetzner token, firewall that allows port 8443 only from this host's IPv4, worker snapshot), then set `METIS_BURST_MODE=hetzner`
   and the other `METIS_BURST_*` values in `.env`. Put the worker's public certificate, named `worker-cert.pem`, in `deploy/burst-ca/` (`METIS_BURST_CA_FILE=/etc/metis/burst/worker-cert.pem`) and the model `manifest.json` in `deploy/registry/`; compose mounts the certificate file and the manifest folder read-only (`up` fails until `worker-cert.pem` exists; with burst off, an empty file satisfies the mount), and keeps the boot counter on the `burststate` volume. **[check]** with burst on,
   submit one model prediction and one MD prep from the site: a server named `metis-burst-...` appears in the Hetzner console, the job
   finishes, and the server is deleted after `METIS_BURST_IDLE_S`. With burst off and a small host, a heavy job can be killed at the
   container memory cap.
8. **Smoke test from outside the host** (replace the host name):
   - `curl -sI http://<METIS_DOMAIN>/` answers 308 to `https://`.
   - `curl -sI https://<METIS_DOMAIN>/` answers 200 with `strict-transport-security`, `content-security-policy`, `x-content-type-options`,
     `referrer-policy`, `permissions-policy`, `cross-origin-opener-policy` and **no** `server:` header.
   - `curl -s https://<METIS_DOMAIN>/api/health/ready` prints `{"status":"ok"}` (database reachable).
   - `curl -s -o /dev/null -w '%{http_code}\n' https://<METIS_DOMAIN>/lead/` prints 404, and `https://<METIS_DOMAIN>/_headers` prints 404.
   - `curl -s https://<METIS_DOMAIN>:8000/` fails (the app port is not published) and the same for 5432, 6379, 9000.
   - In a browser: open the site, check there are no CSP violations in the console, and that `/draw/frame.html` (structure editor) loads.
9. **Object store (not bundled).** This stack has no object store service: the MinIO community image is no longer published on Docker Hub or
   Quay, and no backend code path uses an object store (`docs/OPERATIONS.md` section 1). Leave `METIS_OBJECT_STORE_*` unset. To use an
   S3-compatible store you run elsewhere, set `METIS_OBJECT_STORE_ENDPOINT`, `_ACCESS_KEY` and `_SECRET_KEY` together (the settings check
   refuses a partly set or placeholder value) with a key limited to one bucket (`s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`,
   `s3:ListBucket`). **Object store data is not covered by the backup script**; if a store starts holding user data, mirror it into the same
   rotation, otherwise it will outlive the 30-day deletion promise.
10. **Backups and drills.** Sections 7 and 8. Do not invite anyone before the first backup, the restore drill and the deletion drill pass.
11. **Monitoring.** Section 9.
12. **Invite.** Put the invited addresses in `METIS_INVITE_ALLOWLIST` (exact addresses), `dc up -d app`.

## 4. TLS proxy and client addresses

### 4.1 What the proxy does (`deploy/Caddyfile`, service `proxy`)

Caddy was chosen over nginx + certbot because it obtains and renews certificates itself (ACME HTTP-01 on port 80), redirects
HTTP to HTTPS, speaks HTTP/2 and HTTP/3 and needs no cron job or reload hook: fewer moving parts for a one-host preview.
The trade-off is a smaller pool of operators who know it; nothing in the app depends on Caddy.

- One origin: `/api/*` goes to `app:8000` with the `/api` prefix stripped (the app serves `/auth`, `/projects`, ... at its root;
  `docs/WEB_WIRING.md`); everything else is the static site from `build/web`. Lead Studio paths and `/_headers` answer 404.
- Headers are a translation of `web/_headers`: HSTS, nosniff, `no-referrer`, Permissions-Policy and COOP on everything; the strict CSP
  on every static path; the two looser policies only for `/vendor/ketcher/*` and `/draw/frame.html` + `/draw/bridge.js`. The proxy applies the
  strict policy to every other static path, whereas `_headers` lists them one by one, so it is the same or stricter. A test compares the policy
  text and the path sets. The API's own HSTS header (it sets one on TLS requests) is replaced by the proxy's, never duplicated. `Server` and `X-Powered-By` are removed.
- Request body caps (the app enforces its own, the proxy rejects earlier): 2 MiB default (`DEFAULT_MAX_BODY`), 22 MiB for `/mdprep` and
  `/dockprep` JSON (base64 structure files, `DOCKPREP_MAX_BODY`), 2 GiB only for `PUT /mdprep/jobs/<id>/results/(prod.xtc|prod.tpr|em.gro)`
  (`MDPREP_UPLOAD_MAX`, streamed to disk by the route). Any other route that someone adds is capped at 2 MiB by default.
- Timeouts: headers must arrive in 10 s, idle keep-alive 2 min, upstream connect 5 s, first response byte 180 s. Body and write timeouts are
  deliberately unlimited because a 2 GiB upload or a big download is a long transfer; the size caps bound them. **Trade-off:** a slow client can hold a
  connection open while sending a body. For the invite-only preview that is acceptable; for a public launch add a request-rate limit in front.
- Responses are streamed unbuffered (`flush_interval -1`) so server-sent events (Lead Studio, later) work.
- No access log (the URL carries query strings; the app disables its own access log for the same reason). Errors go to the container log.
- The admin endpoint listens on `127.0.0.1:2019` inside the container only; it is used by the healthcheck.

### 4.2 `METIS_ACCOUNTS_TRUST_PROXY=true`: when it is safe

The app then trusts only the **last** `X-Forwarded-For` hop. That is safe exactly when all of these hold, and they do for the stack as shipped:

1. The app is reachable only through the proxy: the compose file does not publish port 8000, and the app sits on the `backend` and `edge` networks only.
2. The proxy **overwrites** the header (`header_up X-Forwarded-For {remote_host}`) with the address of the TCP peer it saw, so a client cannot
   supply the value the app reads. `X-Real-IP` and `Forwarded` are dropped.
3. Nothing else on the host can reach the app network (do not publish ports from other containers on `backend`/`edge`).

It is **not** safe, and the setting must stay `false`, if you publish the app port, add a published sidecar to the app networks or run the app without the proxy.
Wrong in the other direction is also harmful: with `false` behind the proxy every client shares the proxy's address and the per-IP login and
registration limits lock everyone out together.

### 4.3 A CDN or second proxy in front of Caddy

Then Caddy sees the CDN's address, not the user's. Either leave the CDN out for the preview (recommended), or: set Caddy's `trusted_proxies` for
the CDN's address ranges in the `servers` block of the Caddyfile and replace the `header_up X-Forwarded-For {remote_host}` line with
`header_up X-Forwarded-For {http.request.header.CF-Connecting-IP}` (or your CDN's equivalent), **and** firewall port 443 so only the CDN can connect. Test with a request that
carries a forged `X-Forwarded-For`; the app must see the CDN-reported address only. This is untested here.

### 4.4 Certificates

Issued and renewed automatically into the `caddydata` volume. Losing that volume only means re-issuing (watch Let's Encrypt's rate limits).
The monitor (section 9) warns at 14 days and alerts at 5 days remaining when `METIS_PROBE_EXTERNAL_URL` is set.

## 5. Postgres: TLS, authentication, privileges

- `pg-tls-init` runs `deploy/postgres/gen-certs.sh` once: a private CA (10 years) and a server certificate for `postgres` / `localhost` (825 days, re-issued under the same CA when less than 30 days remain; re-run the job
  after `docker compose up` to renew). The server key lives only in the `pgtls` volume; only `ca.crt` is shared (volume `pgca`, read-only) with the app, migrate, maintenance and ops containers.
- `sslmode=verify-full` with that CA is used in every database URL, which protects against both eavesdropping and a rogue host answering as `postgres` on the container network. `require` would encrypt but not authenticate the
  server. A private CA is enough because the only clients are our own containers.
- `deploy/postgres/pg_hba.conf` (loaded with `hba_file`): network logins only from the `backend` subnet `172.28.80.0/24` (fixed in `docker-compose.yml`; change both together), only with TLS, only `scram-sha-256`,
  only `metis_app_login` and `metis_owner` on database `metis` and `metis_backup` on any database (the scratch database of the restore check); every plaintext or other login is rejected. The Unix socket inside the container is `trust`
  (that is the entrypoint's and the healthcheck's door; it is not reachable from other containers).
- Application role: `metis_app_login`, member of `metis_app`, not superuser, no `BYPASSRLS`, no `CREATEDB`/`CREATEROLE`, cannot create objects in `public` (`docs/DB_SCHEMA.md`).
  `metis_owner` (schema owner and bootstrap superuser of the official image) is used only by `migrate`, `provision-roles`, the deletion drill and the owner-side restore.
- `password_encryption=scram-sha-256`, `ssl_min_protocol_version=TLSv1.2`.
- **UNVERIFIED:** that Postgres accepts the key's ownership/permissions in the container (the script `chown`s it to uid 999 and sets 0600) and that the first TLS login works. Step 6 of section 3 checks it.

## 6. Environment and secrets

`deploy/.env` (mode 600, never committed) is the single source. The app container receives only the allow-listed names in `docker-compose.yml` (`docs/OPERATIONS.md` section 1): never the Postgres
owner password, the migration URL or the Redis password. The proxy gets `METIS_DOMAIN`, `METIS_ACME_EMAIL`, `METIS_ACME_CA`. The backup container gets the backup-role URL and the **public** key only.
Rotating `METIS_SECRET_KEY` signs everyone out. There is no secret in this repository; `deploy/.env.example` holds placeholders.

## 7. Backups

### 7.1 Key set-up (once, off the server)

    age-keygen -o metis-backup.key        # prints the PUBLIC key (age1...); keep the file OFFLINE (two copies, e.g. password manager + printed)
    # put only the age1... value in deploy/.env as METIS_BACKUP_AGE_RECIPIENT

gpg works too: `gpg --export --armor <id> > backup-public.asc`, mount that file into the backup container and set `METIS_BACKUP_GPG_PUBKEY_FILE` (and optionally `METIS_BACKUP_GPG_RECIPIENT`).
**The private key is never on the server.** If you lose it, every backup is unreadable; there is no recovery. When you rotate keys, keep the old private key for 28 days (the retention window) so older backups stay readable.

### 7.2 What a run does (`deploy/backup/metis_backup.py backup`)

1. Opens a repeatable-read snapshot, computes per-table row counts and a checksum over every row, and takes `pg_dump --format=custom` of that same snapshot (exact, no race with live writes).
2. Restores the dump into a throwaway database (created and dropped by `metis_backup`) and compares row counts, row checksums and catalog counts (policies, functions, indexes, constraints, triggers). Any difference fails the run and writes nothing.
3. Encrypts with the **public** key (`age -r` or `gpg --encrypt`), deletes the plaintext, checks the encrypted file's size and header (it cannot decrypt: no private key), writes a manifest `metis-db-<time>.json` (table names, counts and checksums, no data).
4. Archives the MD jobs volume (`METIS_BACKUP_MD_MODE`: `none`, `meta` = files up to 5 MiB, the default, or `full`; symlinks are never followed), re-reads the archive, encrypts it.
5. Rotates: the newest backup per calendar day for `METIS_BACKUP_KEEP_DAILY` (7) days and the newest per ISO week for `METIS_BACKUP_KEEP_WEEKLY` (4) weeks. The default keeps every backup younger than 28 days. The script refuses settings that
   could keep a backup older than 30 days (the account-deletion promise, `docs/OPERATIONS.md` section 6) unless you set `METIS_BACKUP_ALLOW_LONG_RETENTION=1`, in which case you must purge deleted users' data from old backups yourself.
6. Writes `last_backup.json` (`ok`, time, files or error) which the monitor reads. Exit code: 0 success, 1 any failure, 2 configuration error. Temporary plaintext lives in `/backups/.tmp/run-*` with mode 0700 and is removed in a `finally`.

Run it: `dc --profile ops run --rm backup`. Schedule (host cron, daily, 02:30), and alert on failure through the monitor:

    30 2 * * *  cd /srv/metis && docker compose -f deploy/docker-compose.yml --env-file deploy/.env --profile ops run --rm backup >>/var/log/metis-backup.log 2>&1

The `last_backup.json` age check in the monitor (alert after 36 h by default) is the safety net if cron itself stops. Backups sit in the `backups` volume. **Copy them off the host**
(otherwise a lost disk loses the data and the backups together), with something that mirrors deletions so the 30-day promise holds off-host too, for example
`rclone sync /var/lib/docker/volumes/<project>_backups/_data remote:metis-backups --exclude '.tmp/**'` (`sync`, not `copy`), run after the backup. The destination is encrypted at rest by the backups themselves.
Do not skip the encryption step for any copy: backups contain user account data and uploaded structures.

### 7.3 What is NOT backed up

- Redis (not used for state), the Caddy certificate volume (re-issued), the `studiocache` volume (rebuildable), `.env` (keep it in your password manager),
  and MD job files above the `meta` size limit unless `METIS_BACKUP_MD_MODE=full`.
- There is no WAL archiving and no point-in-time recovery.

### 7.4 RPO and RTO, as achieved (not aspirations)

- **RPO** = time since the last successful backup. With the daily cron above: up to 24 h plus the run time. Data written after the dump is lost. If the host disk dies before the off-host copy ran, the RPO is the age of the last off-host copy.
  A shorter RPO needs a shorter cron interval (the run is cheap at preview size) or WAL archiving, which is not built.
- **RTO** is not measured by anyone yet. The mechanical part is: provision a host, install Docker, restore `.env`, bring the stack up (migrations), decrypt and `pg_restore` (seconds to minutes for a preview-size database; the script verifies the result against the manifest),
  re-issue the certificate. Realistically a few hours, dominated by getting a host and DNS. **Measure it in the restore drill and write the number into `OWNER_INPUTS.md`.**
- Restoring puts back the state at backup time, including accounts deleted since. After any restore, **re-apply the deletions** recorded after that backup (`deletion_due_for_purge()` and the audit log list them; `docs/OPERATIONS.md` section 6) before inviting users back.

### 7.5 Restore (disaster or drill)

On a fresh or existing stack (the schema, roles and grants come from migrations; the dump restores data and, with `--clean`, recreates the objects with their original owners, which matters for the SECURITY DEFINER functions):

1. Bring up the data tier and run migrations and role provisioning (section 3 steps 5 and 6). For a drill, use a scratch stack or a copy of `.env` with other volumes, never production.
2. Copy the encrypted backup and its `.json` manifest to the host, and make the private key available **temporarily** (for example `/secure/metis-backup.key`, mode 600).
3. Restore, as the schema owner:

       dc --profile ops run --rm --no-deps \
         -v /secure/metis-backup.key:/key:ro -v /path/to/backups:/restore:ro \
         -e METIS_RESTORE_DATABASE_URL="postgresql://metis_owner:<set-me-owner-password>@postgres:5432/metis?sslmode=verify-full&sslrootcert=/run/pgtls/ca.crt" \
         backup python3 /opt/metis-ops/backup/metis_backup.py restore \
         --file /restore/metis-db-<time>.dump.age --identity /key --clean --workdir /backups/.tmp

   It decrypts to a 0700 temporary directory, runs `pg_restore --clean --if-exists --exit-on-error`, then compares the restored data with the manifest (row counts and checksums) and exits non-zero on any difference.
   (`--no-owner` exists but must not be used on the production schema: it would hand the SECURITY DEFINER functions to the restoring user.)
4. Restore the MD archive if needed: decrypt it the same way (`age -d -i /key -o md.tar.gz <file>`) and extract it into the `mdjobs` volume as uid 10001.
5. `dc up -d`, run the smoke tests (section 3 step 8), then the deletion drill (section 8.2).
6. Remove the key from the host again.

## 8. Drills

### 8.1 Restore drill (before the first invite, then after every change to backup tooling and at least quarterly)

Run section 7.5 into a scratch database or stack and record: the backup file used, the time from "decision to restore" to "restore finished and manifest matched" (your measured RTO ingredient), and whether the app starts against the restored data.
A backup that has never been restored is not a backup. The scripted check (`backup` step 2) proves the *dump* restores; only this drill proves the *encrypted artifact and the private key* do.

### 8.2 Account-deletion drill

    dc --profile ops run --rm deletion-drill

It creates a throwaway account (an address under the reserved `metis-drill.invalid` domain), signs in through the API, creates a project, a consent, a session revocation, a compound, a note and an MD job folder,
calls `DELETE /account/data` and then checks: the account row and every row in every table with an `owner_id` column are gone (the list comes from the catalog, so new tables are covered); the old session cookie is rejected;
signing in again fails; the MD folders are gone; exactly one `deletion_request` row (scope `account`, backups due in about 30 days) exists; the audit log has the user id but no email;
and, with the backups volume mounted, that no backup is older than 30 days. It cleans up after itself and exits non-zero on any failure.

**Expected result: it passes.** Deleting an account stops that user's MD simulations and removes their MD job folders at once (`backend.mdprep.store.delete_owner`). `--md-retention-ok` only exists for a deployment that deliberately keeps the folders until the 14-day purge. `tests/foundation/test_deploy_deletion_drill.py` runs the drill against the real app, and also checks that without the hook it reports exactly that one failure.

**What deletion does not remove, by design:** the live rows go immediately; backups containing the user rotate out within 28 days (default retention); the `audit_log` keeps the user id (no email) and there is no retention job for it. After the backups
rotate, record that in the `deletion_request` row: `SELECT deletion_mark_purged('<id>')` as `metis_operator` (`docs/OPERATIONS.md` section 6). Off-host copies must follow the same rotation (section 7.2).

## 9. Monitoring and alerts

The `monitor` service (`deploy/ops/healthcheck.py check --loop 60`) is the minimum useful set; it needs no third-party service:

| Check | Meaning | Thresholds |
| --- | --- | --- |
| `probe` | `GET http://app:8000/health/ready` answers 200 `{"status":"ok"}` (database reachable), three tries | crit when it fails |
| `probe_external`, `certificate` | the same through the public URL, and days left on the TLS certificate (set `METIS_PROBE_EXTERNAL_URL`) | cert warn < 14 days, crit < 5 |
| `disk` | used percent of the filesystem holding the MD volume, plus room for two (warn) / one (crit) 4 GiB MD jobs | warn 80 %, crit 90 % (`METIS_MONITOR_DISK_*`) |
| `md_overdue` | finished MD job folders older than 16 days (14-day retention + 2 days grace) or queued/running ones stuck for over 30 h: the maintenance runner is not purging | warn |
| `backup` | `last_backup.json`: last run succeeded and is younger than `METIS_MONITOR_BACKUP_MAX_AGE_H` (36) | warn if none yet, crit if failed or stale |

It alerts when a check changes state, reminds every 6 h while it stays bad and announces recovery. Container restart state is visible with `docker compose ps`; for a host-level watchdog use your provider's or an external uptime service.

**Alert channel (the owner plugs this in).** Set either or both in `deploy/.env` and `dc up -d monitor`:

- `METIS_ALERT_WEBHOOK_URL` (https): receives `{"text": "...", "content": "..."}`, which Slack, Mattermost and Discord incoming webhooks accept; ntfy and similar services accept it too through their JSON endpoints.
- SMTP: `METIS_ALERT_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `METIS_ALERT_FROM`, `METIS_ALERT_TO` (STARTTLS by default, implicit TLS on 465; `METIS_ALERT_SMTP_SECURITY=starttls|ssl|none`). Any SMTP relay works; it can be the same provider as the app's mail, but use a separate credential.

With no channel the alert is only logged (`docker compose logs monitor`). Test the channel: `dc run --rm --no-deps monitor python3 /opt/metis-ops/ops/healthcheck.py alert --message "test alert"` must exit 0.

**Maintenance failures.** The always-on `maintenance` service (`python -m backend.maintenance --loop 3600`) records every run in `<MD root>/.maintenance_status.json`; the `monitor` service alerts when the last run failed (it names the failed steps only) or when no run has finished for `METIS_MONITOR_MAINTENANCE_MAX_AGE_H` hours (default 3; set it in the `monitor` service environment). No cron job is needed. `deploy/ops/run-maintenance.sh` is an optional alternative if you prefer a host cron job that alerts on a non-zero exit code.

**Log redaction.** The app logs JSON through `backend.core.logging.RedactionFilter` (`deploy/uvicorn_log_config.json`; the access log is off). Check it any time, and after every upgrade:

    dc --profile ops run --rm backup python3 /opt/metis-ops/ops/healthcheck.py log-config            # static: every uvicorn logger uses the filter
    dc logs --no-color app proxy | python3 deploy/ops/healthcheck.py scan-logs                      # dynamic: what was actually logged

`scan-logs` reads log text from a file or stdin and exits 1 if it finds an email address, a JWT, a session/CSRF cookie, a bearer token, credentials in a URL, a token/password value, SMILES/InChI/molfile content or a token in a query string. It prints the line number and kind only, never the match.

**External uptime service (later).** Point any HTTP checker (UptimeRobot, Better Stack, a cloud provider's health check, ...) at `https://<METIS_DOMAIN>/api/health/ready`, expect HTTP 200 and the body `{"status":"ok"}`, 1-minute interval, 2 failures before alerting, and route its alerts to the same people.
`/api/health` is liveness only (no database); use `/health/ready` for the real signal. It returns no data, so it is safe to expose.

## 10. Rollback

- **Application release.** Before deploying keep the previous images: `docker tag <project>-app:latest <project>-app:previous` (or pin by commit). To roll back: `git checkout <previous tag>`, `scripts/build_web.sh`, `dc up -d --build app maintenance proxy`.
  Migrations are forward-only and checksummed; a release that added a migration cannot be rolled back by redeploying old code onto the new schema unless that migration was backward-compatible. In doubt, restore the pre-deploy backup (section 7.5) into the previous release.
- **Always take a backup right before a deploy that contains a migration:** `dc --profile ops run --rm backup` and confirm exit 0.
- **Bad Caddyfile.** `dc run --rm --no-deps proxy caddy validate` before `dc up -d proxy`; if the proxy fails to start, the previous container is already gone, so restore the previous `deploy/Caddyfile` (git) and `dc up -d proxy`.
- **Bad `.env`.** Compose interpolation errors (`set X in deploy/.env`) happen before anything is changed; restore the previous file from your password manager.
- **Certificates.** If issuance fails, switch `METIS_ACME_CA` to staging, fix DNS/port 80, then switch back.
- **Panic switch.** `dc stop proxy` takes the site offline and leaves data untouched; `dc stop app` as well for a full stop.

## 11. Day-two operations

- Updating the invite list: edit `METIS_INVITE_ALLOWLIST`, `dc up -d app`. Withdrawing an invite does not delete an existing account: it closes the data and compute routes for it (403 `invite_withdrawn`), while the person can still sign in, export and delete their data. See `LAUNCH_CHECKLIST.md` section 3.
- Updating the static site: `scripts/build_web.sh` and nothing else; the proxy serves the directory live.
- Disk full: the monitor warns first. Finished MD jobs are purged after 14 days; free space by stopping new uploads (`dc stop app`) rather than deleting job folders by hand.
- Upgrading Postgres major versions is a dump/restore job (section 7), not an image tag change.
- Image pins: `postgres:16.6-bookworm`, `redis:7.4-alpine`, `caddy:2.8.4-alpine` are tags, not digests; pin digests once an image build and scan pipeline exists (the CI/image work).

## 12. Known gaps (all stated above, repeated here)

1. Caddy, compose wiring and Postgres TLS success path never ran. 2. Real `age` never ran (gpg did). 3. The account-deletion removal of MD folders is covered by a test against the real app, not by a run on a deployed stack.
4. No WAL archiving; RPO is the backup interval; RTO unmeasured. 5. Off-host backup copying is described, not provided. 6. There is no object store to back up. 7. Body and write timeouts are unlimited by design for large uploads.
8. No automated renewal of the Postgres server certificate beyond re-running `pg-tls-init`.
