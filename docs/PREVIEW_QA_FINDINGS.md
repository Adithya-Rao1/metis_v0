# Preview QA findings (waves 6 to 9)

Source: three independent read-only reviews of the Wave 7 head (security, code correctness, web/readiness), 2026-12-03.
They were read from the code; nothing here was run against a live deployment. Status values: OPEN, FIXED-PENDING
(fixed on a branch that is not merged yet), DECISION (needs the owner), DONE.

No critical or high finding was reported. The licence gate, the maintenance runner, the invite-only bypass checks, the
MD prep path and command-injection checks, the docking prep rate limit and fetch, the compose file and the CSP were
reported clean.

## A. Data loss and denial of service (fix first)

| ID | Sev | Finding | Status |
|---|---|---|---|
| S2 | medium | No per-user disk or job-count cap on MD prep. `MAX_JOB_BYTES` is defined and never used; finished jobs are not counted; one user can upload about 2.4 GB per prepared job for 14 days. A dropped upload leaves a `.part` file; concurrent PUTs of one name share a `.part` file. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| C5 | medium-low | Retention is measured from job `created`, not last use: a job can be purged while a result upload or an analysis/viewer job is using it. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| C6 | low-medium | A partly failed `rmtree` can delete `meta.json` first and leak the folder for good (no `meta.json` means never retried). | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| C7 | low | `STALE_AFTER_S` counts from `created` (includes queue wait), so a queued job can be marked stale then later finish with stale `error`/`error_code` still set; `write_meta` uses one fixed `meta.json.tmp`, so concurrent writers can lose updates. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| S7 | low | The purge's "simulation alive" check uses `os.kill(pid, 0)`, which cannot see the API container's processes from the maintenance container. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| S4 | low-medium | A validation failure after `new_job()` leaves a phantom `queued` job that counts toward the 2-job quota for up to 6 h. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| S5 | low-medium | One global 2-worker pool, unbounded queue, 3 h prep timeout: one user can block everyone; MD prep has no ligand size limit. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |
| S6 | low | `/dockprep/depiction` is exempt from the rate limit and shares the structure sandbox. | FIXED-PENDING in `w11/mdprep` (owner decisions: 10 GB per user, 4 GB per job, 50 jobs per user, own depiction limit 300 per 15 min; see docs/OPERATIONS.md, "MD prep limits"). |

## B. Privacy and erasure

| ID | Sev | Finding | Status |
|---|---|---|---|
| S1 | medium | Account deletion did not remove MD prep folders (including `_bilayer_cache`). | FIXED-PENDING in `new/deployment-and-ops` (merged into this branch): `store.delete_owner` plus the account-deletion hook. |
| W7 | medium | Privacy page does not cover MD jobs and uploads (14-day retention), RCSB structure downloads, cookies, the audit log, or invite allowlist handling. The account export does not include MD jobs. | OPEN. Legal wording: DECISION with counsel. |
| W8 | medium | Legal pages are drafts with `[TBD]` placeholders (email provider, contact, governing law). | DECISION (owner and counsel). |
| W12 | low | Account page offers consents nothing uses (training, shared open dataset, analytics, contact); tier numbers are hard-coded. | DECISION: hide or label "not used in the preview". |

## C. Accounts and settings

| ID | Sev | Finding | Status |
|---|---|---|---|
| C1 | medium | Invalid `METIS_SIGNUP_MODE` or `RL_*` values do not refuse startup (the config is built on the first request, so every request fails with 500 including `/health`). The docs say startup is refused. | OPEN. Fix: build `AccountsConfig` in `create_app()`. |
| C2/S3 | low-medium | Allowlist file: a BOM makes the first invitee never match; a non-UTF-8 file turns every sign-up into a 500; no size cap; re-read on every request. | OPEN. Fix: `utf-8-sig`, catch `(OSError, ValueError)`, cap size. |
| C9 | low | No comment syntax in the allowlist: `# invited by carol@x.com` admits `carol@x.com`. | OPEN. Fix: ignore `#` lines and document it. |
| C8 | low | Sign-up mail timing leaks the allowlist. | FIXED-PENDING (Wave 9, now in this branch). |
| C10 | low | `Settings.enable_lead_studio` is unused and parses booleans differently from `lead_studio_enabled()`. | OPEN. Remove the field or delegate. |
| W10 | medium | Session lasts 1 hour with no refresh; long MD sessions lose their page. | DECISION: 8 to 12 hours proposed. |
| C3/C4 | low | `scripts/demo.py`: a `noqa` edit made `url` a URL object (works by accident); the demo banner still says sign-up works but the default is allowlist. | OPEN. |

## D. Web and notices

| ID | Sev | Finding | Status |
|---|---|---|---|
| W1/W2 | high for the "nowhere in deployed" rule | Lead Studio is still in the shared web code: nav entry, `LEAD_HREF`, the `/config` call on every page, `lead/` in the post-login `NEXT_OK`, `/lead/*` entries in `web/_headers`, README section. The web build script excludes `web/lead/`, but nothing forces its use. | OPEN. Fix: delete the shared references and the headers entries. |
| W3 | high | Fragment attribution (not validated) is shown on the compound page. | FIXED-PENDING in the Wave 8 serving branch (`METIS_ENABLE_ATTRIBUTION`, off by default); re-verify against the reviewer's exact lines after the merge. |
| W4 | high | A not-invited user is told "We sent a verification link", and nothing says the beta is invite-only or gives a contact. | OPEN. Needs a contact address: DECISION. |
| W5 | high | The beta banner and legal footer are missing from the home, sign-up/sign-in and legal pages. | OPEN. |
| W6 | medium | The prediction notice is missing on docking prep and MD prep (the MD report says "looks stable"). | OPEN. |
| W9 | medium | No confirm-password field at sign-up; a typo at the verify step silently becomes the password. | OPEN. |
| W11 | medium | Auth forms: errors announced politely (not as alerts), no `aria-invalid`/`aria-describedby`, no focus move on error, silent disabled button. | OPEN. |
| W13 | low | PDB ID is the default input on docking and MD pages but fetching is off unless enabled; "Run on this server" shows even when simulation is off. | DECISION: preview flag values. |
| W-misc | low | "Nothing on this page is a placeholder" on an empty model page; nearest-training-compound labels and SMILES are shown (check dataset licences). | OPEN. |

## E. Data

| ID | Sev | Finding | Status |
|---|---|---|---|
| C11 | low | The six log10 endpoints (ksol, hlm, mlm, caco2 papp and efflux, mppb) drop values at or below zero, which biases training upward; the count is recorded but not flagged in `datasets.yaml`. | OPEN. Note it in the dataset notes and model cards. |

## F. Deploy

| ID | Finding | Status |
|---|---|---|
| D1 | The image has not been built (no Docker here): conda solve, pip solve, tool binaries on the slim base, AmberTools data paths, size, Trivy findings. | CI is the first real check. |
| D2 | Postgres TLS login, Caddy configuration and the compose stack have never run. | Needs a host. |
| D3 | The MD tools were missing from the Wave 7 image; the Wave 9 image adds them. | FIXED-PENDING real build. |
