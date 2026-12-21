# Test baseline

Date: 2026-12-02. Branch: new/preview-gating-and-baseline-tests (uncommitted working tree). Python 3.12 venv of metis_v0, `PYTHONPATH=.`.

## Command

A single `pytest tests` does NOT collect: several test directories reuse basenames (`test_router.py` in dockprep and mdprep) and import sibling `conftest`/test modules by bare name (`from conftest import H`, `from test_schema_redteam import ...`), so the suite only collects one directory at a time. The baseline was therefore taken per directory:

```
for d in tests/*/; do PYTHONPATH=. python -m pytest ${d%/} -rsfE -q -p no:cacheprovider; done
```

The machine was shared with other agents running test suites at the same time, so timing-sensitive tests (speed assertions, Playwright timeouts) were unreliable. Failures were re-run in isolation (below).

## Results per directory

| Directory | Passed | Failed | Skipped | Other |
|---|---|---|---|---|
| tests/accounts | 115 | 0 | 0 | |
| tests/api | 137 | 0 | 0 | |
| tests/contract | 16 | 0 | 0 | |
| tests/data | 85 | 0 | 0 | |
| tests/db | 67 | 0 | 0 | |
| tests/dockprep | 63 | 0 | 1 | |
| tests/e2e | 27 | 2 | 0 | |
| tests/foundation | 98 | 0 | 0 | |
| tests/leadstudio | 280 | 4 | 4 | |
| tests/maintenance | 7 | 0 | 0 | |
| tests/mdprep | 59 | 0 | 1 | |
| tests/admet | 90 | 0 | 1 | |
| tests/security | 894 | 8 | 0 | 26 xfailed (run before the security test fixes below) |
| tests/web | 209 | 1 | 0 | |
| Total | 2147 | 15 | 7 | 26 xfailed |

Security note: the 8 failures were 7 stale FreeSolv tests plus the Ketcher test. After fixing the stale tests, `tests/security/test_wave1_redteam.py` and `test_wave2_redteam.py` were re-run: 211 passed, 7 xfailed. The whole of tests/security was not re-run after the fix (about 28 minutes under load), so its exact post-fix total is not recorded. The Ketcher failure passed in isolation.

## Remaining failures

Re-run in isolation (idle machine):

- tests/e2e/test_access.py::test_home_page_layout_and_reduced_motion_under_the_real_csp: Playwright 60 s timeout under load; passed in isolation (flaky under load).
- tests/e2e/test_journey.py::test_f_docking_prep_on_1m17_fixture: Playwright timeout waiting for `[data-testid=protein-report]`; passed in isolation (flaky under load).
- tests/security/wave3/test_wave3_web.py::test_ketcher_runs_under_its_csp_with_no_network_and_no_storage: passed in isolation (flaky under load).
- tests/leadstudio/test_embed.py::test_morgan_speed_100: wall-clock assertion `< 0.1 s`; load-dependent, fails on a busy machine.
- tests/leadstudio/test_scoring.py::test_speed: `73.6 < 20` in isolation on a busy machine; load-dependent timing assertion.
- tests/leadstudio/test_wave4.py::test_a_full_mock_run_logs_no_structure: passed in isolation; fails only when run after other tests in the directory (captured log came back empty; `caplog` ordering issue).

Reproducible, real failures:

- tests/leadstudio/test_wave4.py::test_no_log_call_in_the_service_code_mentions_a_structure: fails. Cause: a static scan finds `backend/mdprep/ligand.py:131: log.warn('Ligand', 'Protonation state', [('Source', 'deposited chemical component'), ...` and treats it as a log call mentioning a structure. Not caused by the FreeSolv change; needs an owner decision (adjust the scan or the log wording).
- tests/web/test_screenshots.py::test_screenshot[03_add_compounds-add.html?p=aaaaaaaa-0000-4000-8000-000000000001-1280-900-#check .tag]: fails (also in isolation). Cause: `TimeoutError: Page.wait_for_selector: Timeout 30000ms exceeded` waiting for `#check .tag` to be visible on add.html; the `.tag` span is only rendered by web/js/add.js when there are check items, so the screenshot fixture probably needs input or the selector is stale. Not investigated further.

## Skipped tests and reasons

- tests/dockprep/test_sites.py:114: fpocket binary not installed.
- tests/leadstudio/test_adapt.py:8: policy-adapter package is optional and needs torch.
- tests/leadstudio/test_embed.py:79: could not import `transformers`.
- tests/leadstudio/test_policy.py:67: DQN policy is optional and needs torch.
- tests/leadstudio/test_wave5_lead2.py:153: could not import `torch`.
- tests/mdprep/test_pipeline_e2e.py:25: MD preparation tools are not installed.
- tests/admet/test_admet_train.py:119: could not import `chemprop`.

Missing external tools or packages: fpocket, MD preparation tools, torch, transformers, chemprop. Playwright (Chromium) is present and used by the e2e/web/security browser tests.

## Licence-status test fixes behind this baseline

FreeSolv was cleared (CC-BY-4.0, owner-verified 2026-11-05, commit 9c9de74), and the seven OpenADMET ExpansionRx datasets are cleared; the four OpenADMET CYP datasets are pending. No datasets are currently `excluded` in `admet/data/datasets.yaml`, so tests of the excluded gate use a temporary manifest with an `excluded` entry, and tests of the pending gate use `OADMET_CYP3A4`.
