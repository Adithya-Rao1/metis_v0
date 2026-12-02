# Invite-only preview: wave plan

Goal: a preview for invited beta users with docking prep, MD prep, QSAR (after owner verification) and ADMET models.
Lead Studio and molecular generation stay off. The preview is outside the external security review (G4).
Each wave runs on its own branch `new/<wave-title>`, worked by agents in separate git worktrees. At the end of a wave
the owner reviews, commits and pushes, then the next wave starts.

| Wave | Branch | Content |
|---|---|---|
| 6 | new/preview-gating-and-baseline | launch flags and Lead Studio/generation kill switch; invite-only sign-up by email allowlist; beta notice and model-output disclaimers; fix stale FreeSolv tests; full-suite baseline |
| 7 | new/docking-and-md-prep-hardening | MD prep accessibility tests; schedule the 14-day purge; rate limit /dockprep; licence rows for tool dependencies |
| 8 | new/admet-models-and-ui | benchmarks vs baselines (G2); model cards; registry publish; CPU inference; hide fragment attribution; CYP once the owner confirms the licence |
| 9 | new/deployment-and-ops | CPU image (RDKit, AmberTools, GROMACS, torch-cpu); CI image build, scan, SBOM; compose env allow-list; TLS proxy; real mailer; Postgres TLS and backups; monitoring; backup and deletion drills |
| 10 | new/qsar-integration | only after the owner verifies qsarkit: speed preset, sandboxed job module, caps, ChEMBL allowlist and attribution, Metis-styled page |
| 11 | new/preview-qa | independent QA and fixes |
| 12 | new/preview-launch | go-live checklist and invites |

Owner-side track: domain, mail provider, lawyer review, beta user list, qsarkit verification, licence confirmations
(CYP, AqSolDB, tool dependencies).

GPU training of the 7 cleared OpenADMET endpoints runs on the Lambda box in `~/metis-v1-storage/train/` (its own Python 3.12
environment); artifacts are pulled back and benchmarked in Wave 8.
