# Launch checklist: go/no-go, day-0 smoke test, invites, monitoring, rollback

Audience: the owner or operator on launch day. This file only orders and gates the work; the how lives in
`docs/runbooks/DEPLOY.md` (host, stack, backups, drills, monitoring, rollback), `docs/runbooks/OWNER_INPUTS.md` (every value
and decision you supply), `docs/runbooks/IMAGE_AND_CI.md` (the image), `docs/OPERATIONS.md` (settings and behaviour) and
`docs/PREVIEW_QA_FINDINGS.md` (open findings).

**Status of this file.** Written without a host, a domain, a mail provider or a container runtime, from the code and the
documents above. **Nothing in sections 2 to 6 has been run against a live deployment.** Items marked **[unverified]** were read
from code or docs only; items marked **[check]** need you to look at real output. `scripts/invites.py` (section 3) was tested
locally against real files (`tests/accounts/test_invites_cli.py`); that is the only part exercised. `dc` means
`docker compose -f deploy/docker-compose.yml --env-file deploy/.env`, as in DEPLOY.md.

## 1. Go / no-go gates (all must be true before the first invite)

Do not send the first invite while any line is unticked. "Evidence" is what you keep (a log excerpt, a date, a link); write it
next to the line.

| # | Gate | Where it is defined | Evidence to record |
|---|---|---|---|
| L1 | **Owner items done.** Every box in `OWNER_INPUTS.md` sections A to E is ticked or consciously waived: host and region, mail provider, alert channel, MD backup mode, off-host backup destination, RTO/RPO decision, `METIS_DOMAIN` and DNS, firewall, all values in section C, the backup key (section D). | `OWNER_INPUTS.md` | the ticked file; measured RTO written into section A |
| L2 | **The image was built by CI, not by hand.** The `image` workflow (`.github/workflows/image.yml`) ran green on the release commit: build, Trivy (HIGH/CRITICAL fixable), tools check, read-only smoke start. The SBOM artifact `metis-app-sbom-cyclonedx` exists. Image size and Trivy findings were read, and any `.trivyignore` entry was reviewed. **[unverified]** the workflow has never run; `IMAGE_AND_CI.md` section 6 lists everything that can still fail (conda solve, torch CPU wheel, AmberTools data paths). | `IMAGE_AND_CI.md` sections 3 and 6 | URL of the green run; commit SHA; image size |
| L3 | **The stack comes up from that commit** and the checks in DEPLOY.md section 3 pass: `dc config -q` silent, `caddy validate`, `migrate` exit 0, `provision-roles`, the Postgres TLS check (`(True,)`, plaintext refused), `dc ps` with no restarting service, and the outside-the-host `curl` checks (step 8). **[unverified]** Caddy, compose wiring and Postgres TLS have never run (DEPLOY.md section 1). | `DEPLOY.md` section 3 | terminal log |
| L4 | **Mail works end to end.** `METIS_MAIL_BACKEND=smtp`, `METIS_PUBLIC_BASE_URL=https://<METIS_DOMAIN>` and the `METIS_SMTP_*` values are set (production refuses to start otherwise), SPF/DKIM/DMARC are published, and a real verification mail reaches a real inbox (not spam) from the day-0 test in section 2. **[unverified]** `SmtpMailer` has only run against a local fake server (`OPERATIONS.md` section 1). Without this nobody can verify an address. | `OPERATIONS.md` section 1; `OWNER_INPUTS.md` B, C | the received mail (headers show DKIM pass) |
| L5 | **Deletion drill passes.** `dc --profile ops run --rm deletion-drill` exits 0, run against the deployed stack. It covers rows, session rejection, MD folders and the backup-age check. | `DEPLOY.md` section 8.2 | drill output |
| L6 | **Backup restore verified.** At least one backup ran (`dc --profile ops run --rm backup`, exit 0), the cron entry is installed, the off-host copy ran, and the restore drill (DEPLOY.md 7.5 / 8.1) restored the **encrypted artifact with the real private key** into a scratch stack and matched the manifest. The real `age` command line has never run (only gpg did): this drill is its first test. **[unverified]** | `DEPLOY.md` sections 7 and 8.1 | backup file name; measured RTO (minutes, date) |
| L7 | **Monitor alerting reaches a human.** `dc run --rm --no-deps monitor python3 /opt/metis-ops/ops/healthcheck.py alert --message "test alert"` exits 0 **and** the named on-call person confirms they received it on the channel they actually read. Then stop the app for a minute (`dc stop app`) and confirm a `probe` alert arrives, and a recovery message after `dc up -d app`. `METIS_PROBE_EXTERNAL_URL` is set so the certificate and external probes run. | `DEPLOY.md` section 9 | screenshot or message of both alerts |
| L8 | **Lawyer-reviewed legal text is live.** `docs/legal/*.md` and `web/legal/*.html` are the reviewed versions, with no `[TBD]` left (today `PRIVACY_POLICY.md` still has `[TBD]` for the mail provider and the contact), and `METIS_TERMS_VERSION` matches the reviewed version (changing it forces everyone to re-accept). Counsel should specifically check statements against the system: MD job retention (14 days) and RCSB downloads are not in the privacy text yet (finding W7); the account export does not include MD jobs; the draft says data is "encrypted at rest" but no document in the repository shows database or disk encryption (only the backups are encrypted). | `PREVIEW_QA_FINDINGS.md` W7, W8; `OWNER_INPUTS.md` F | reviewer name and date |
| L9 | **Licences decided.** `docs/LICENSES.md` rows that ship in the image have a recorded decision and status other than `pending`: AmberTools, GROMACS, fpocket, MDAnalysis, ParmEd, gemmi, propka, packmol-memgen (do not enable the membrane builder until its row is checked), and the licence of the data behind each shipped model with the attribution the model cards need (OpenADMET ExpansionRx data is recorded as cleared by the owner on 2026-12-02, CC BY 4.0, attribute OpenADMET and Expansion Therapeutics). CYP data stays out until confirmed. | `LICENSES.md`; `IMAGE_AND_CI.md` section 7 | updated `LICENSES.md` |
| L10 | **Lead Studio is off in the deployed stack.** `METIS_ENABLE_LEAD_STUDIO` unset or `0`; see the day-0 check in section 2 (step 9). | `OPERATIONS.md` section 1 | the two outputs |
| L11 | **Open findings reviewed.** Each OPEN or FIXED-PENDING row of `PREVIEW_QA_FINDINGS.md` is either fixed in the commit you deploy or accepted in writing. Check at least W4 to W6 (notices and invite-only wording), W7/W8 (legal) and D1 to D3 (never-run deploy parts, closed by L2 and L3). | `PREVIEW_QA_FINDINGS.md` | the file with statuses updated |
| L12 | **Preview flags set on purpose.** `METIS_SIGNUP_MODE=allowlist`; `METIS_DOCKPREP_FETCH` set to `1` only if you want users to fetch PDB entries from RCSB (off means PDB-ID input fails; finding W13); `METIS_MD_RUN` is not allow-listed in compose, so "Run on this server" stays off. Decide and write down both. | `OPERATIONS.md` section 1; `docker-compose.yml` | the `.env` lines (without secrets) |
| L13 | **Beta welcome note and invite list ready.** `docs/BETA_WELCOME.md` approved by you (it is a draft), the list of addresses exists, and you have a way to tell people when the preview is down. | `OWNER_INPUTS.md` F; `docs/BETA_WELCOME.md` | the approved text |

No-go rule: a failed or skipped L2 to L7, or a failed step of section 2, is a no-go. L8 to L9 are legal exposure: a no-go unless you accept the risk in
writing. Everything else is a judgement call, but record it.

## 2. Day-0 smoke test (after L1 to L3 and L7, before the first real invite; it is also the test for L4 and L5)

Use two **real mailboxes you control**: one you will put on the allowlist (call it `invited`) and one you will not
(`uninvited`). Do not use `.invalid` addresses for the sign-up steps: they cannot receive mail. Use a fresh browser profile.
Mind the sign-up limits when repeating steps: 3 sign-ups per address and 10 per client address per hour
(`rl_register_email`, `rl_register_ip` in `backend/accounts/config.py`).

Before step 1, add `invited` to the allowlist with section 3 and apply it. Expected results are what the code does today;
anything else is a defect, stop and fix it.

1. **Sign up as the invited address.** Open `https://<METIS_DOMAIN>/auth.html`, tick the terms, register `invited`.
   Expect the page to say a verification link was sent (the response is the same for every address, `POST /auth/register`
   answers 202 `{"status":"verification_sent"}`). **[check]** the mail arrives within a few minutes, from the configured
   sender, and the link points at `https://<METIS_DOMAIN>/auth.html?verify=...`.
2. **Sign up as the uninvited address.** Same form. Expect the same visible answer and **no mail at all**, and no account
   (nothing is created and no mail is sent for a not-invited address, `OPERATIONS.md` section 1). Wait 10 minutes, check
   spam. Then confirm on the host that no account was created without printing addresses:
   `dc exec postgres psql -U metis_owner -d metis -c "select count(*) from app_user"` must be exactly one higher than before step 1
   (the invited account only). **[check]** (the command was not run)
3. **Verify.** Open the link from step 1 and complete verification (the verify step may ask you to confirm the password; the
   token is single use and expires after 24 hours). Then sign in. Expect the beta banner on every page and the terms
   acceptance to be recorded. An unverified or wrongly spelled address must not be able to sign in.
4. **Project and compounds.** Create a project and add two or three compounds (a SMILES such as aspirin and one
   deliberately invalid string). Expect the valid ones accepted, the invalid one refused with a message, no server error.
5. **Prediction.** Run a prediction for the shipped ADMET endpoints and wait for the job to finish. Expect results with
   uncertainty and the "prediction, not a measurement" notice, and `GET https://<METIS_DOMAIN>/api/models` to list the shipped
   models. **[unverified]** The weights are not in git (`admet/registry/artifacts` is git-ignored). Before building the image, copy the
   preview registry (exactly LogD, KSOL and MPPB; built by `scripts/build_preview_registry.py`, see `MODEL_SHIP_DECISION.md`)
   into `admet/registry/`, then confirm `/api/models` lists only those three and that CPU inference works in the image (chemprop and
   torch pins are not known to match the training environment, `IMAGE_AND_CI.md` section 7). On the Lambda box the same registry
   already loaded and predicted on CPU.
6. **Docking prep.** On `docking.html` prepare a small ligand (SMILES), and a protein by **uploading a PDB file** (PDB-ID
   fetch only works if `METIS_DOCKPREP_FETCH=1`). Expect the prepared outputs and, if `fpocket` is on `PATH` in the image, pockets.
   The shared docking-prep budget is 30 requests per 15 minutes per
   user (`rl_dockprep_user`), answered 429 with `Retry-After`.
7. **MD prep.** On `mdprep.html` create a prep job from a small protein and ligand and wait for `done`. Download the bundle.
   **[check]** AmberTools (`tleap`, `antechamber`, `sqm`) and GROMACS actually run inside the image: this is their first real
   execution (`IMAGE_AND_CI.md` section 6). `GET /api/mdprep/tools` shows which tools the app found. "Run on this server" should be
   absent or refused (simulation is off).
8. **Account export and deletion.** On `account.html` download the data export (`GET /account/data`, file
   `metis-export.json`; it holds account, projects, compounds, predictions, measurements, notes, consents, terms and audit
   rows, **not** MD jobs, finding W7). Then delete the account (needs the password; `DELETE /account/data` answers
   `backups_purge_within_days: 30`). Expect: signed out, signing in again fails, the project is gone, and on the host the MD
   folder of that user is gone from the `mdjobs` volume (`delete_owner`). Run `dc --profile ops run --rm deletion-drill` as
   well (L5). Re-add `invited` and repeat step 1 to 3 if you want an account left for you.
9. **Lead Studio is off.** From outside the host:
   `curl -s https://<METIS_DOMAIN>/api/config` must print `{"lead_studio":false}`, and
   `curl -s -o /dev/null -w '%{http_code}\n' https://<METIS_DOMAIN>/lead/` and `.../api/lead/` must print `404`
   (the proxy answers 404 for `/lead`, `/lead/*` and `/_headers`; the app mounts no `/lead` routes unless the flag is on).
10. **Operations.** `dc ps` shows no restart loop; `dc logs --no-color app proxy | python3 deploy/ops/healthcheck.py scan-logs`
    exits 0 (no email, token or SMILES in the logs); a backup ran; the monitor sent no alert you did not expect.

Record the date, commit and result of each step. A failed step is a no-go until fixed and re-run.

## 3. Invite procedure

The allowlist is exact addresses only, case-insensitive and NFKC-normalised. `alice+x@example.org` is a different address
from `alice@example.org` (no plus folding); `@example.org` and `*@example.org` match nothing. The default is
`METIS_SIGNUP_MODE=allowlist`: an empty list admits nobody.

There are two places for entries (`backend/accounts/config.py`, merged by the app):

- **Inline** `METIS_INVITE_ALLOWLIST` in `deploy/.env` (comma, semicolon, space or newline separated). A change needs
  `dc up -d app`, which restarts the API: prediction jobs running in it end as "interrupted by restart"
  (`OPERATIONS.md` section 5), so do it between jobs.
- **File** `METIS_INVITE_ALLOWLIST_FILE`, parsed again whenever its modification time or size changes, so an edit applies to
  the next sign-up **without a restart**. Compose mounts the directory `deploy/invites/` read-only at `/etc/metis/invites`
  (a directory, not one file, because `scripts/invites.py` replaces the file by rename and a single-file bind mount would keep
  showing the old one). To use it: put `invites.txt` in `deploy/invites/` with mode 0644 (the app runs as an unprivileged
  user and must be able to read it; the directory is git-ignored), set `METIS_INVITE_ALLOWLIST_FILE=/etc/metis/invites/invites.txt`
  in `deploy/.env`, `dc up -d app` once, and then test with a real sign-up. **[unverified]** The mount has never run on a host.
  If the app cannot read the file it fails closed and logs a warning.

`scripts/invites.py` edits the file format (it uses the app's own parser from `backend.accounts.config`). Run it on a
machine with the repository and its Python environment, never anything that sends mail or touches the network.

```
python scripts/invites.py --file invites.txt validate           # before and after every change
python scripts/invites.py --file invites.txt add alice@example.org bob@example.org
python scripts/invites.py --file invites.txt check alice@example.org     # would sign-up admit it? exit 0 yes, 1 no
python scripts/invites.py --file invites.txt list --inline      # one line to paste into METIS_INVITE_ALLOWLIST
python scripts/invites.py --file invites.txt remove bob@example.org
```

`add` and `remove` change nothing when any argument is refused (duplicate, not an exact address, not on the list), keep
comments, and write atomically. A line `carol@example.org  # invited by dave` is one invite; the comment is ignored by the
app. `check` looks at the file only, not the inline value.

**To invite someone**

1. `validate`, then `add` the address (one per person; use the exact address they will sign up with).
2. Apply it: inline mode: paste `list --inline` into `METIS_INVITE_ALLOWLIST` in `deploy/.env`, then `dc up -d app`; file mode:
   nothing to do after the write (check with `check`).
3. Send the invitation yourself with `docs/BETA_WELCOME.md` (once approved). The app never sends an invitation: the user
   signs up on `auth.html` with that address and receives the verification mail from the app.
4. Confirm with `check`, and when the person has signed up, ask them for confirmation; do not look up accounts by email in the
   database as a routine.

**To remove someone**: `remove`, then apply as above. **Before** they have an account this stops the sign-up. **After** they
have one, the account and its data stay, but every part of Metis that uses data or compute (projects, predictions, docking
and MD prep, QSAR) answers 403 `invite_withdrawn` and the web page says the invitation was withdrawn. They can still sign in,
open their account page, download their data and delete their account. Adding the address back restores access with
nothing lost. This applies in `allowlist` mode only; in `open` mode nobody is withdrawn. Their running MD or QSAR jobs
and stored files are not removed until they delete them or the 14-day retention purge runs.

Never paste the allowlist into chat, tickets or logs. The file holds personal data: keep it out of git (`.env`
and everything in `deploy/invites/` already are) and mode 0644 only because the container must read it; the host directory
itself should be readable by the operator only.

## 4. Monitoring: day 0 and week 1

What the monitor covers is in `DEPLOY.md` section 9 (probe, external probe, certificate, disk, MD overdue, backup, maintenance).
Add these human checks on top. All commands use `dc`.

**Day 0 (first invite day), at invite time, +1 hour, +4 hours and end of day**

- `dc ps` shows every service healthy, none restarting; `curl -s https://<METIS_DOMAIN>/api/health/ready` prints `{"status":"ok"}`.
- `dc logs --since 1h app proxy | python3 deploy/ops/healthcheck.py scan-logs` exits 0. Read the app log for errors by class name (it
  holds no addresses or structures).
- Each invitee who signed up received the mail (ask them), nobody reports a missing mail. Watch the mail provider's own bounce
  and spam dashboard: that is outside this repository.
- Disk: `df -h` on the volume holding `mdjobs` and the Docker data directory; the monitor warns at 80 percent. MD jobs can
  reach 4 GiB each and 10 GiB per user (`OPERATIONS.md`, "MD prep limits").
- Memory and CPU: `docker stats --no-stream`. The `app` service is capped at 8 GiB and 4 CPUs in `docker-compose.yml`; MD prep and
  chemprop inference share that budget. **[unverified]** the real peak is unmeasured. An out-of-memory kill shows as a restart in `dc ps`.
- The first scheduled backup ran (`last_backup.json` ok) and was copied off the host.

**Week 1, once a day**

- Backup ran and is younger than 36 hours; the off-host copy is the same age; no alert is silenced.
- Certificate days left (monitor warns at 14).
- Maintenance loop alive (the monitor alerts if no run finished for 3 hours or the last run failed); MD jobs older than 14 days are
  purged (`md_overdue` stays quiet).
- Deletion requests: `SELECT * FROM deletion_due_for_purge()` as the operator role lists requests whose backups are due for
  purge; nothing should be due in the first 30 days. After the first deletion drill or real deletion, remember the 30-day promise.
- Rate-limit pressure: users reporting HTTP 429 on prediction, docking prep or MD prep (the limits are in `OPERATIONS.md`).
- Feedback channel: read the contact mailbox daily; list what users hit and file it.
- At the end of week 1: re-run the restore drill if backup tooling changed, re-read `PREVIEW_QA_FINDINGS.md`, and decide whether to invite
  the next cohort.

## 5. Rollback

Full detail is in `DEPLOY.md` section 10; the order to try:

1. **Stop new harm fast (panic switch).** `dc stop proxy` takes the site offline and leaves data untouched; `dc stop app` as well for
   a full stop. Tell invitees (you need an out-of-band channel, L13).
2. **Bad release.** Keep the previous image (`docker tag <project>-app:latest <project>-app:previous`) and previous tag. Roll back
   with `git checkout <previous tag>`, `scripts/build_web.sh`, `dc up -d --build app maintenance proxy`. If the release added a
   migration, redeploying old code onto the new schema is only safe when the migration was backward-compatible; otherwise restore the
   backup taken **right before** that deploy (`DEPLOY.md` 7.5), then re-apply deletions recorded after it (`DEPLOY.md` 7.4).
3. **Bad `.env`, Caddyfile or certificate:** `DEPLOY.md` section 10 bullets.
4. **Withdraw invitations:** remove the entries (section 3); existing accounts stay (see above).
5. **Data incident:** stop the proxy first, keep the logs (`dc logs`), preserve the volumes, and take legal advice before notifying;
   this repository has no incident procedure beyond the panic switch. **[unverified]**
6. **Back to a known state:** after any restore, run the smoke test in section 2 steps 1 to 3 and 9, then the deletion drill.

## 6. Known limitations to tell beta users

Say these in the welcome note (`docs/BETA_WELCOME.md`) and again when asked. Each is true of the code or runbooks today.

- Invite-only beta; features, results and availability can change or stop without notice. There is no support promise and no
  uptime promise (RPO is the 24 hour backup interval, RTO is unmeasured: `DEPLOY.md` section 7.4).
- Predictions are model estimates with an uncertainty, **not measurements**, and are not advice. Models cover only what the release
  ships (expected: LogD, KSOL and MPPB; one company's chemical series dominates the training data of the OpenADMET endpoints, so
  the applicable domain is narrow). **[unverified]** the shipped list: see section 2 step 5.
- No molecule generation and no Lead Studio. No QSAR module (wave 10 is not in the preview unless added later).
- Docking prep prepares inputs (ligand, protein, site, config files); it does not run docking. MD prep prepares a simulation
  bundle and analyses a trajectory you upload; running the simulation on the server is off. MD prep results are one run with
  no replicates, and the "stability" wording in the report is not a guarantee.
- MD prep job folders (inputs, uploads, results) are deleted automatically 14 days after creation, and at once when you delete
  your account. Per-user limits: 10 GB of job data, 50 job folders, 2 queued or running jobs, 120 heavy atoms per ligand.
  Uploaded trajectory files can be at most 2 GiB. The account export does not include MD jobs.
- Deleting an account removes the live data immediately; encrypted backups containing it rotate out within about 4 weeks
  (default retention 28 days; the promise is 30 days). Audit rows keep your user id, not your email.
- A session lasts 10 hours and does not refresh; long MD sessions need a new sign-in after that. A new terms version forces
  re-acceptance before anything else works.
- PDB-ID fetch from RCSB works only if the operator enabled it; otherwise upload a file.
- Mail: only addresses on the invite list receive a verification mail; the sign-up page shows the same answer to everyone.
  If nothing arrives, check spam, then write to the contact address.
- The service has been independently reviewed only by internal read-only QA, not by an external security review (the preview is
  outside the external security review, gate G4 of `docs/LAUNCH_PREVIEW_PLAN.md`).
