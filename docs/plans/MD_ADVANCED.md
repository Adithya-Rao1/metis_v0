# MD prep: advanced mode (tiers 1 to 3)

Status: plan, written 2026-12-18. Branch `new/md-advanced`. Everything is behind `METIS_ENABLE_MD_ADVANCED` (off by default).

## 1. Goal

Let an experienced user review and change the choices Metis makes while preparing a protein-ligand MD system, and edit the
simulation protocol afterwards, without leaving Metis and without losing the change log. The standard (default) flow must
not change in behaviour, output or limits.

In scope (soluble systems, Amber force field, GROMACS output as today):

1. **Tier 1, editable setup stages.** A review step after inspection where the user can override each automatic choice
   (protonation, disulfides, heteroatoms, termini) before the system is built. Every override is recorded in the change log.
2. **Tier 2, structure edits.** Per-residue protonation states, disulfide bonds, which crystal waters and ions to keep,
   terminal treatment per chain, and point mutations (stretch goal, test-gated, see 6.4).
3. **Tier 3, protocol editor.** Form control of the minimization, equilibration stages, production run, thermostat,
   barostat, restraints and output frequency, plus a typed allow-list of raw MDP overrides. Also usable **after** a system
   has been built: "edit protocol" regenerates the MDP files and `run.sh` of an existing prepared job without rebuilding.

Out of scope: membrane builder, CHARMM force field, loop modelling for missing residues (gaps stay capped and reported as
today), arbitrary user topologies or force-field files, any change to the burst worker or its deployment.

## 2. How it fits the current code

| Today | Advanced mode |
| --- | --- |
| `POST /mdprep/inspect` runs `worker.py inspect` (gemmi, 60 s) | same endpoint, new optional `advanced: true`; also returns titratable residues with PROPKA pKa, disulfide candidates, heteroatom list, termini per chain, gaps |
| `POST /mdprep/jobs` carries `PrepareReq`, worker builds with `prepare.prepare(Options)` | `PrepareReq` gains an optional `advanced` object (typed spec, section 4); `Options.extra` carries it; each stage reads the spec |
| `gromacs.write_protocol(workdir, membrane, prod_ns, T)` hard-codes stages | takes a `Protocol` (defaults reproduce today's files byte for byte) |
| Bundle, change log, README | unchanged; plus `recipe.json` (the full spec used) and "User override" entries |
| Burst: prepare runs on the worker VM | unchanged. The spec travels in `meta.json` params like every other option |

Consequences that drive the rollout:

* The worker VM runs its own checkout. An advanced `prepare` therefore needs the new code on the worker. Until the worker is
  updated, the flag stays off in production: the API refuses advanced requests (404 for the new routes, 422 for the new
  fields). The worker is not touched by this work.
* "Edit protocol" regenerates text files from `run/` on the API host (pure Python, no GROMACS needed). The GROMACS `grompp`
  check is best effort: it runs where `gmx` exists (staging, worker) and is reported as "not checked" otherwise.

## 3. Components

### 3.1 Backend (`backend/mdprep/`)

* `advanced.py` (new): pydantic models for the spec (section 4), the validators, and `apply_*` helpers. No subprocess calls.
* `analysis_adv.py` (new): `advanced_inspect(structure, ph)`: runs PDB2PQR+PROPKA once on the selected chains and returns
  titratable residues (chain, number, name, pKa, default state, buried flag), disulfide candidates (SG-SG distance under 2.5 A),
  heteroatoms (waters, ions, other) with counts and nearest-ligand distance, termini per chain, gaps, alternate locations.
* `protein.py`: `extract_protein` honours keep-lists; `protonate` accepts per-residue overrides (applied by renaming
  HIS/ASP/GLU/LYS/CYS residues to their Amber state names after PDB2PQR, then re-adding the right hydrogens through tleap's
  residue templates); disulfides are written as SSBOND/`bond` commands; terminal handling per chain end.
* `build.py`: `build_soluble` accepts kept waters/ions (rename map to Amber ion residues), explicit disulfide bonds, and
  the water-box buffer/salt as today.
* `gromacs.py`: `write_protocol` reads a `Protocol`; the default `Protocol` equals the current `STAGES`, so default output is
  identical (asserted by a golden-file test).
* `protocol_edit.py` (new): `regenerate(run_dir, protocol, log)` for a prepared job.
* `router.py`: flag gate; `PrepareReq.advanced`; `POST /mdprep/jobs/{jid}/protocol` (edit protocol of a done prepare job),
  `GET /mdprep/jobs/{jid}/recipe`. Limits: one active protocol edit per job, same quota rules as other jobs.
* `settings`: `METIS_ENABLE_MD_ADVANCED` read like the other feature flags; `/config` exposes `md_advanced: true|false`.

### 3.2 Frontend (`web/mdprep.html`, `web/js/mdprep.js`, new `web/js/mdadv.js`)

* A checkbox "Advanced options" under the structure step, shown only when `config.md_advanced === true`.
* After Inspect (advanced), a review panel with tabs: Protonation (table with pKa and a state select per residue),
  Disulfides (checkbox list), Water and ions (keep none / within N A of the ligand / all, ion checklist), Termini (per chain),
  Mutations (rows, stretch), Protocol (stage table and coupling form, raw-override box).
* Every control shows its default and marks a changed value. "Reset to defaults" per tab.
* "Download recipe" and "Load recipe" (JSON) for reproducibility.
* On a finished prepare job: "Edit protocol" opens the Protocol tab with the job's current values; Apply regenerates files.
* Server text goes through `textContent` only, as everywhere else. No new third-party script, no inline script (CSP stays).

## 4. The spec (the only new input)

```
advanced = {
  "protonation": [{"chain": "A", "resnum": 57, "state": "HID"}],         # <= 200 entries
  "disulfides":  {"mode": "auto"|"none"|"explicit", "pairs": [[{"chain":"A","resnum":22},{"chain":"A","resnum":87}]]},
  "water":       {"mode": "none"|"near_ligand"|"all", "radius_A": 5.0},
  "ions":        ["ZN", "MG", ...],                                      # allow-list, section 6.2
  "termini":     [{"chain": "A", "n": "auto"|"charged"|"cap", "c": "auto"|"charged"|"cap"}],
  "mutations":   [{"chain": "A", "resnum": 72, "to": "ALA"}],            # <= 5, stretch
  "protocol":    {...}
}
protocol = {
  "em":   {"steps": 10000, "emtol": 500, "restraint_fc": 1000},
  "equil": [{"name": "nvt", "ns": 0.1, "ensemble": "NVT"|"NPT", "restraint_fc": 1000, "temperature": 303.15}, ...],  # 1..8 stages
  "prod": {"ns": 100, "dt_fs": 2, "restraint_fc": 0},
  "thermostat": {"type": "v-rescale"|"nose-hoover", "tau_t_ps": 1.0},
  "barostat":   {"type": "c-rescale"|"parrinello-rahman", "tau_p_ps": 5.0, "pressure_bar": 1.0},
  "restraints": {"selection": "heavy"|"backbone"|"ligand_heavy"|"none"},
  "output": {"xtc_every_ps": 50, "energy_every_ps": 2},
  "seed": 20260101,
  "mdp_overrides": {"nstcalcenergy": "100"}                              # allow-list, section 6.3
}
```

All fields optional. Missing means today's default. The whole object is validated server-side with `extra="forbid"`.

## 5. Safety rules (non-negotiable)

1. No user text is ever executed, interpolated into a shell command, or used as a file path. Spec values are typed (enums,
   bounded numbers, residue ids). Chain and residue ids match the same patterns as today.
2. Raw MDP overrides are restricted to a key allow-list with per-key types and ranges. Never `include`, `define` (except
   our own `-DPOSRES -DPOSRES_FC=n`), `tinit`, `nsteps` outside the stage's own limit, or anything that names a file.
3. Resource limits are unchanged and enforced on the result: total simulated time (sum of all stages) stays within the existing
   per-job limit (`prod_ns` max 2000 ns today; the sum of equilibration stages is capped at 50 ns), stage count at 8,
   `dt` at 2 fs (4 fs only with an explicit hydrogen-mass setting, which is out of scope), output volume estimated up front
   and refused if a trajectory could exceed `MAX_JOB_BYTES`.
4. Physical sanity checks run before the job is accepted and again after the build: net charge, atom counts, minimum
   interatomic distance, no NaN coordinates, tleap clean, and (where `gmx` exists) `grompp` on the minimization input.
5. Every override appears in `CHANGELOG.md` and `recipe.json` as a warning-level "User override" entry with before and after.
6. Defaults and the existing UI path are untouched. The flag off means the new fields and routes do not exist.
7. Existing meta.json files without the new keys keep working (all reads use defaults).

## 6. Design decisions and risks

### 6.1 Protonation overrides
PDB2PQR already names states with Amber names (HID/HIE/HIP, ASH, GLH, LYN, CYX, CYM). The override replaces the residue name
in the protonated PDB and drops that residue's hydrogens so tleap rebuilds them from the Amber template. Allowed targets per
residue are limited to the legal states of its type (HIS: HID/HIE/HIP, ASP: ASP/ASH, GLU: GLU/GLH, LYS: LYS/LYN, CYS:
CYS/CYM/CYX). Risk: a wrong residue key silently does nothing. Mitigation: unknown keys are a 422 listing them.

### 6.2 Ions and waters
Ions: only ZN, MG, CA, NA, K, CL, MN are offered, mapped to the Amber ion residue names available in the loaded
`leaprc.water.tip3p`. Anything else is rejected with a clear message. Coordinating residues for metals are not
parametrized specially (no bonded model); the UI says so. Waters: keep none (today), within a radius of the ligand, or all.

### 6.3 MDP allow-list
Typed keys such as `nstcalcenergy`, `nstcomm`, `comm-mode`, `tau_t`, `compressibility`, `DispCorr`, `rvdw`, `rcoulomb`,
`fourierspacing`, `nsttcouple`, `nstpcouple`. Cut-offs stay in 0.9 to 1.4 nm. A generated MDP is re-read and checked.

### 6.4 Mutations (stretch)
Replace the residue name, keep backbone and CB, delete the other side-chain atoms, and let PDB2PQR rebuild the missing heavy
atoms, then rely on the restrained minimization. Quality is uneven, so this ships only if the Lambda test matrix passes
(builds, grompp, minimization converges, no clashes under 1.2 A after EM) for a defined set of cases. If it does not
pass, the mutation control is left out and the plan notes it. Always shown with a warning that the structure is modelled.

### 6.5 Interaction with burst mode
The spec is plain JSON in `meta.json` and travels with the folder archive. The API side validates, so a malformed spec is
rejected before anything is queued. A worker on old code would ignore unknown params and return a standard bundle; this is
why the flag stays off in production until the worker is updated, and why the API compares the bundle's `recipe.json` with
the request after the job (mismatch is reported as a failed job, not a silent standard result).

### 6.6 Corrections found while validating this plan against the code

1. `simulation.py` hard-codes the stage names (`em, nvt, npt1..npt4, prod`) for progress. Fix: the builder writes
   `stages.json` (ordered stage names) next to the MDP files; `simulation.progress` and `run.sh` read it, falling back to the
   old list. Default stage names stay unchanged, custom stage counts get `eq1..eqN`.
2. PROPKA and PDB2PQR exist only on the worker, so the advanced inspection is a job, not a synchronous call: new op
   `advinspect` (timeout 300 s) added to `runner.TIMEOUTS`, `burst.runtime.REMOTE_OPS` and the worker allow-list. This is one
   more reason the worker needs the new code before the flag is enabled in production.
3. Feature-flag plumbing follows QSAR: `settings.md_advanced_enabled()`, `/config` key `md_advanced`, compose env
   `METIS_ENABLE_MD_ADVANCED`, `.env.example`. MD routes already exist, so the new routes check the flag per request.
4. `inspect.Report` already carries disulfides, ions, metals, gaps and truncation; the advanced inspection reuses it and adds
   only PROPKA output, heteroatom distances and termini.

## 7. Tests

Run locally for fast ones; **large and tool-dependent tests run on the Lambda box** (`~/metis-test`, env with AmberTools,
GROMACS, PDB2PQR, Playwright).

1. **Unit (local):** spec validation (every field, bounds, enums, unknown keys, injection strings), MDP generation (golden
   default equals today's output; each protocol knob changes exactly its line), allow-list enforcement, recipe round trip,
   change-log entries, regeneration idempotence.
2. **API (local, Postgres via pgserver):** flag off hides everything; flag on accepts valid specs; quota, owner scoping, 404 on
   other users' jobs; bundle contents; `recipe.json` endpoint; oversize and malformed bodies.
3. **Pipeline (Lambda, real tools):** default prepare byte-identical to baseline on 1M17; advanced prepares with each
   override family (protonation, disulfide, waters, ions, termini); `grompp` passes on every generated stage; a short
   minimization and a few hundred steps of MD run on the result; net charge and atom count assertions; negative cases.
4. **Protocol edit (Lambda):** edit a finished job, rerun grompp for all stages, compare changed lines only.
5. **Browser (Lambda, Playwright against a real stack):** advanced panel appears only with the flag; tab edits; recipe download
   and load; edit protocol on a finished job; no console errors; no requests to other hosts; accessibility checks (labels,
   keyboard) like the existing a11y suite.
6. **Regression:** the whole existing `tests/mdprep`, `tests/web`, `tests/burst` suites, plus `tests/security` for the MD
   routes. All must pass unchanged except for explicitly updated assertions.
7. **Security:** fuzz the spec with long strings, unicode, newlines, path-like values and huge arrays (all rejected); verify no
   file outside the job folder is created; verify limits cannot be exceeded by combining options.

## 8. Rollout

1. Implement and test on branch `new/md-advanced` (off `new/burst-compute`).
2. Push the branch to GitHub (approved), same commit style, no trailers.
3. **Staging on the Lambda box:** a full stack (pgserver Postgres, the app, static web) on a new port under `~/metis-test`,
   flag on, real tools, reachable through an SSH tunnel; a disposable staging account. The live Lambda servers and `~/mdenv`
   are not touched.
4. **Production:** ship code with the flag off (web files, app image, no config change except none). Existing behaviour is
   unchanged and verified after the deploy. Enabling in production needs (a) the worker checkout updated and (b) the
   owner's go-ahead; both are explicit follow-ups.
5. Rollback: previous image tag and web copy are kept; the flag off already hides everything.

## 9. Acceptance criteria

* Flag off: production behaviour identical, `/config` shows `md_advanced: false`, new routes 404, new fields 422.
* Flag on (staging): a user can inspect a structure with advanced details, change protonation, disulfides, waters, ions and
  termini, edit the protocol, build, download a bundle that passes `grompp`, and edit the protocol of the finished job.
* The change log lists every override; `recipe.json` reproduces the same bundle.
* Default flow output is unchanged (golden test).
* All suites pass; the new tests cover each rule in section 5.

## 9. Implementation status

Built and tested (real tools on the Lambda box, no Docker):
- Typed spec with bounds and allow-lists (`advanced.py`); structure edits for protonation, disulfides, kept waters and ions,
  chain ends and mutations (`adv_prep.py`); protocol writer driven by a `Protocol`, with golden files proving the default
  output is unchanged (`gromacs.py`, `tests/mdprep/golden`); custom equilibration stages via `stages.json`.
- `POST /mdprep/jobs` accepts `advanced`; `POST /mdprep/jobs/{id}/protocol` edits a prepared job; `GET .../recipe` returns
  the choices. All answer 404 unless `METIS_ENABLE_MD_ADVANCED` is set.
- Web: Advanced panel (structure and protocol), recipe save and load, Edit protocol on a prepared job.
- GROMACS `grompp` accepts the generated files for custom stages, Nose-Hoover, Parrinello-Rahman, 1 fs and backbone restraints.

Not built (deferred, not hidden):
- Residue picker driven by an inspection of the structure (PROPKA pKa, metal sites, SG distances). Residues are typed by
  chain and number; wrong ones are refused with a message. This is the `advinspect` op in section 6.6 item 2.
- Membrane systems, CHARMM force field, loop modelling. Mutations are a modelled side chain, labelled as such.
- Production needs the burst worker on the same code before the flag is enabled (prepare runs there).
