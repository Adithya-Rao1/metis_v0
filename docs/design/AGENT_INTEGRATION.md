# Agent integration plan

Users connect their own agent (Claude Code, Codex, any MCP client) to Metis with a scoped token and an MCP server, and the agent runs drug discovery workflows through the existing API. Metis never stores an agent or model-provider login.

## Architecture

```
agent (user's machine or cloud) --MCP--> Metis MCP server --HTTPS + bearer token--> Metis API (same auth, RLS, quotas)
```

- One authorization path: the MCP server is a thin client of the public API, so every rule that binds a browser session binds an agent.
- Hosted endpoint at `/mcp` for agents that take a URL and header, plus a pip-installable stdio package for the rest.

## Tokens (phase 1)

- Table `api_token` (migration `0011`, owner RLS): id, owner, name, sha256 of the token, 8-character display prefix, scopes, created, expires, last used, revoked. The raw token (`mts_...`) is shown once.
- Create, list and revoke under `/account/tokens`, cookie session only: a token cannot mint tokens.
- Bearer auth is a new branch in `accounts/deps.py::_authenticate`. CSRF is skipped only when the request carries a bearer header and no session cookie. Terms and invite checks still apply, and RLS still binds the user.
- Scopes: `read` (GET), `write` (project edits), `run` (starts jobs). No scope reaches account deletion, data deletion, admin or token routes.
- Per-token rate limit through `rate_limit_hit`, the existing job quotas, and an `audit_log` row per call (token id, route template, status; never bodies).
- Defaults: 90-day expiry, 5 live tokens per user.

## Credits (phase 1b)

- Everyone can create tokens. Agent calls spend Metis credits that users buy; agent-started jobs also count against the same rate limits and job quotas as the website.
- Ledger table (append-only, owner RLS): purchases, debits, refunds, each with a token id and job id. Balance is the sum, read inside the same transaction as the debit so two calls cannot overspend.
- A job debits when it is accepted and refunds if it fails before producing output. Failed or rejected calls cost nothing.
- Every token has a spend cap per day and per month (default set by the user at creation), so a looping agent stops by itself. A zero balance returns 402 with the balance and the price list.
- Price list in one table keyed by tool (for example per compound for predictions, per job for QSAR, MD prep and simulation), served by `/credits/prices` so the agent can read it.
- Purchases through a hosted checkout (Stripe is the assumed processor); card data never touches Metis. Needs the operator's own processor account and keys, terms and refund text, and tax handling before launch.

## Tools (phase 2)

Names map to existing routes. Results are compact JSON plus ids and download links, never prose.

| Area | Tools | Routes |
|---|---|---|
| Projects | `list_projects`, `create_project`, `get_project`, `add_compounds`, `add_note`, `add_measurement`, `export_project` | `/projects/...`, `/export` |
| Prediction | `list_models`, `predict`, `get_job`, `get_uncertainty` | `/models`, `/projects/{id}/predict`, `/jobs/{id}`, `/predictions/{id}/uncertainty` |
| Ranking | `pareto`, `get_ranking`, `set_ranking` | `/projects/{id}/pareto`, `/ranking` |
| QSAR | `qsar_train`, `qsar_status`, `qsar_predict`, `qsar_report` | `/qsar/jobs/...` |
| Docking prep | `fetch_pdb`, `prepare_protein`, `find_sites`, `prepare_ligand` | `/dockprep/...` |
| Molecular dynamics | `md_forcefields`, `md_inspect`, `md_audit`, `md_prepare`, `md_status`, `md_bundle`, `md_simulate`, `md_analysis`, `md_report`, `md_viewer` | `/mdprep/...` |
| Structure prediction (phase 4) | `predict_structure` | new, Boltz on the GPU worker |

Long jobs are submit then poll: the tool returns a job id, and `get_job` or `md_status` reports progress. Not exposed: deletes, accounts, admin, tokens.

## Trust and safety

- Text returned by Metis (compound names, notes, uploaded file contents) is data. Tool descriptions say so, and no tool accepts a shell command or an arbitrary URL.
- Expensive jobs return an estimate first and need `run`.
- The agent activity view lists each call so users see what their agent did and can revoke the token.
- AlphaFold 3 weights stay out (non-commercial). Boltz is MIT-licensed; its weights get a licence check before shipping.

## Phases

| Phase | Work | Done when |
|---|---|---|
| 1 | `api_token`, bearer auth, scopes, limits, audit, Account page | Tests: expired, revoked, wrong scope, cross-user, token never stored raw or logged, CSRF skip only for bearer |
| 1b | Credit ledger, prices, spend caps, purchase flow | Tests: no overspend under concurrent calls, refund on failed job, cap stops a loop, 402 at zero |
| 2 | MCP server and tools, setup snippets for Claude Code and Codex | A real agent finishes the demo workflow on staging |
| 3 | Workflow guide served to agents, activity view, demo hardening | Recorded demo reruns from a script |
| 4 | Boltz structure prediction tool | Output feeds docking prep and MD prep |
| 5 | OAuth for connectors that require it | Connects without pasting a token |

## Demo (staging only)

1. Account page: create a token, copy the one-line setup command.
2. Agent prompt: build an EGFR project from eight inhibitors, run ADMET with uncertainty, add the QSAR score, compute the Pareto front, and rank.
3. The agent audits and prepares 1M17 with erlotinib for MD, then reads the finished staging run's report and opens the trajectory viewer.
4. Show the activity view, revoke the token, and show the next call failing with 401.

## Decisions needed

1. Decided: tokens for everyone, bought-credit model, agent jobs share the web quotas.
2. Does the website itself stay free within its quotas, with credits only for agent and API use?
3. Prices per tool, and whether new accounts get free starter credits.
4. Hosted endpoint first (recommended), with the installable package second for local-file workflows.
5. Token defaults: 90 days and 5 tokens.
6. Verify the Codex and Claude Code connection syntax against their current docs during phase 2.
