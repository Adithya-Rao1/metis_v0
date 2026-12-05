# Owner inputs: every value and decision the preview needs from you

Nothing in the repository is bound to a domain, a mail provider or a host provider: everything below is a variable or a decision. Tick each line;
`docs/runbooks/DEPLOY.md` says where each value goes. "File" means `deploy/.env` unless stated. Never put real values in the repository.

## A. Decisions (no value to type, but the deploy depends on them)

- [ ] **Host provider and region.** Any Linux host with Docker Compose v2. Pick the region with the data-protection rules you promise users in mind.
- [ ] **Host sizing.** Suggested floor: 4 vCPU, 8 GiB RAM, 100 GiB SSD with burst compute on (16 GiB without it) (the app is capped at 3 GiB / 3 CPUs by default in compose, sized for an 8 GB host with burst compute on; raise `METIS_APP_MEM` on a bigger host or when burst is off; Postgres, MinIO, Redis, Caddy and the monitor need a few GiB more; MD jobs are up to 4 GiB each with two running and 14 days of finished jobs kept; backups add to this). Decide, then set the disk alert thresholds if different.
- [ ] **Mail provider** (an SMTP relay or API with SPF/DKIM/DMARC support for your sending domain). Without it invited users cannot verify their address.
- [ ] **Alert channel**: a webhook (Slack, Mattermost, Discord, ntfy, ...) or an SMTP mailbox that a human actually reads, and who is on call for it.
- [ ] **MD data in backups**: `none`, `meta` (default: small files only) or `full` (can be tens of GB). Depends on whether you promise users that job results survive a disaster.
- [x] **MD folders at account deletion.** Done: deleting an account stops that user's simulations and removes their MD job folders at once (`backend/mdprep/store.py delete_owner`); the deletion drill checks it. Nothing to decide.
- [ ] **Off-host backup destination** (object storage, another host). The script keeps backups on the host's `backups` volume only; copying them off-host with deletion-mirroring is yours (DEPLOY.md section 7.2).
- [ ] **RTO and RPO you are willing to promise** (as achieved today: RPO = backup interval, 24 h with the daily cron; RTO unmeasured until you run the restore drill). Record the measured RTO here: ____ minutes on ____ (date).
- [ ] **CDN or second proxy in front of Caddy?** Recommended no for the preview. If yes, `METIS_ACCOUNTS_TRUST_PROXY` handling changes (DEPLOY.md section 4.3).
- [ ] **Terms version** (`METIS_TERMS_VERSION`) once legal review is done; changing it forces every user to re-accept.
- [ ] **Container image pinning policy** (tags today; digests after the image pipeline exists).

## B. DNS and network

- [ ] **`METIS_DOMAIN`**: the public host name of the preview (for example `preview.<your-domain>`). Goes into `.env`.
- [ ] **A record** `<METIS_DOMAIN> -> <host IPv4>`; **AAAA** if the host has IPv6 (an AAAA that does not work breaks certificate issuance).
- [ ] **Firewall / security group**: allow inbound tcp 80 and 443 (and udp 443 for HTTP/3) from anywhere; allow ssh only from your addresses; allow nothing else.
- [ ] **Mail DNS** for the sender domain at the mail provider: SPF, DKIM, DMARC records exactly as the provider states.
- [ ] **CAA record** (optional hardening): `0 issue "letsencrypt.org"` if you want only Let's Encrypt to issue for the domain.

## C. Values for `deploy/.env` (placeholders are `<set-me...>` in `deploy/.env.example`)

| Variable | What you provide | How |
| --- | --- | --- |
| `METIS_DOMAIN` | host name from B | text |
| `METIS_ACME_EMAIL` | contact address for certificate expiry notices | a mailbox you read |
| `METIS_ACME_CA` | optional: staging ACME URL for the first trial | leave unset for production |
| `METIS_ENV` | `production` | |
| `POSTGRES_PASSWORD` | owner password | `python3 -c "import secrets;print(secrets.token_urlsafe(32))"` |
| `METIS_APP_DB_PASSWORD` | password of the `metis_app_login` role | same |
| `METIS_BACKUP_DB_PASSWORD` | password of the `metis_backup` role | same |
| `METIS_DATABASE_URL`, `METIS_MIGRATION_URL`, `METIS_BACKUP_DATABASE_URL` | the three URLs with the passwords above, `sslmode=verify-full&sslrootcert=/run/pgtls/ca.crt` | percent-encode special characters |
| `METIS_SECRET_KEY` | at least 64 random bytes | `secrets.token_urlsafe(64)` |
| `REDIS_PASSWORD`, `METIS_REDIS_URL` | Redis password and URL | |
| `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | MinIO root credential (operator only, never given to the app) | |
| `METIS_OBJECT_STORE_ACCESS_KEY`, `METIS_OBJECT_STORE_SECRET_KEY`, `METIS_OBJECT_STORE_BUCKET` | a bucket-scoped key you create in MinIO after first start | DEPLOY.md section 3 step 9 |
| `METIS_SIGNUP_MODE` | keep `allowlist` | |
| `METIS_INVITE_ALLOWLIST` (or `_FILE`) | the exact invited email addresses | comma/newline separated |
| `METIS_ACCOUNTS_TRUST_PROXY` | `true` for the bundled Caddy (default in the example) | see DEPLOY.md section 4.2 |
| `METIS_BACKUP_AGE_RECIPIENT` | the age **public** key (or the gpg public key file, see D) | section D |
| `METIS_BACKUP_KEEP_DAILY`, `METIS_BACKUP_KEEP_WEEKLY`, `METIS_BACKUP_MD_MODE` | retention; defaults 7, 4 (every backup younger than 28 days: inside the 30-day deletion promise), `meta` | |
| `METIS_ALERT_WEBHOOK_URL` and/or `METIS_ALERT_SMTP_HOST`, `METIS_ALERT_SMTP_PORT`, `METIS_ALERT_SMTP_USER`, `METIS_ALERT_SMTP_PASSWORD`, `METIS_ALERT_FROM`, `METIS_ALERT_TO` | the alert channel from A | |
| `METIS_PROBE_EXTERNAL_URL` | `https://<METIS_DOMAIN>/api/health/ready` once DNS works | |
| `METIS_MONITOR_DISK_WARN_PCT`, `METIS_MONITOR_DISK_CRIT_PCT`, `METIS_MONITOR_BACKUP_MAX_AGE_H` | thresholds if you disagree with 80, 90, 36 | |
| `METIS_MAIL_BACKEND=smtp`, `METIS_SMTP_HOST`, `METIS_SMTP_PORT`, `METIS_SMTP_SECURITY`, `METIS_SMTP_USERNAME`, `METIS_SMTP_PASSWORD`, `METIS_SMTP_FROM` | the mail provider from A (Postmark: host `smtp.postmarkapp.com`, port 587, STARTTLS, the Server API token as both username and password, sender on `send.metis-bio.com`) | |
| Optional | `METIS_LEAD_DOCK_URL`, `STUDIO_*` (Lead Studio stays off: `METIS_ENABLE_LEAD_STUDIO=0`) | |

## D. Backup key (do this on your own computer, not the server)

- [ ] Install `age` and run `age-keygen -o metis-backup.key`. Put the printed `age1...` public key in `METIS_BACKUP_AGE_RECIPIENT`. (Alternative: a gpg key; export the public key, mount it into the backup container, set `METIS_BACKUP_GPG_PUBKEY_FILE`.)
- [ ] Store `metis-backup.key` offline in two places (password manager plus a printed or offline copy). **If it is lost, all backups are unreadable.** It must never be on the server except temporarily during a restore.
- [ ] Decide who besides you can restore (key custodian) and write it down.
- [ ] After a key rotation, keep the old private key for 28 days.

## E. Accounts and tools you must open

- [ ] Server SSH access for the operator, with key-only login.
- [ ] Container registry or build access if the host will not build images itself (the compose file builds from the repository).
- [ ] An off-host backup destination credential (write-only if possible) for the copy job.
- [ ] A status/uptime service account if you want an external probe (optional; section 9 of DEPLOY.md).

## F. Things only you can confirm before the first invite

- [ ] The restore drill (DEPLOY.md 8.1) passed on a scratch stack; measured RTO recorded above.
- [ ] The deletion drill (8.2) passed (or the MD gap was accepted, see A).
- [ ] The alert channel test message arrived (`healthcheck.py alert --message "test alert"`).
- [ ] `curl` smoke tests from outside the host passed (DEPLOY.md section 3 step 8), including that port 8000 is not reachable.
- [ ] Legal documents under `docs/legal/` are the reviewed ones and `METIS_TERMS_VERSION` matches.
- [ ] You have the list of invited addresses and a way to tell people when the preview is down.
