# Which ADMET models ship in the preview

Decision (owner, 2026-12-03): ship only the endpoints that clearly beat the baseline. The G2 gate has no numeric
threshold, so this is a judgement on the benchmark below, not an automated rule.

All seven endpoints were trained as 20-member Chemprop v2 ensembles with conformal intervals on scaffold splits
(OpenADMET ExpansionRx, CC BY 4.0). Baseline: random forest. Lower RMSE is better; RMSE is on the model's own target
scale (log10 for everything except LogD). The 5x2cv paired t-test compares ensemble against random forest.

| Endpoint | RMSE ensemble | RMSE RF | R2 ensemble | 5x2cv p | Interval coverage (target 0.90) | Decision |
|---|---|---|---|---|---|---|
| logd_oadmet | 0.457 | 0.764 | 0.872 | 0.009 | 0.90 | SHIP |
| ksol_oadmet | 0.587 | 0.709 | 0.546 | 0.005 | 0.88 | SHIP |
| mppb_oadmet | 0.350 | 0.421 | 0.622 | 0.001 | 0.93 to 0.96 | SHIP |
| mlm_clint_oadmet | 0.514 | 0.530 | 0.517 | 0.014 | 0.88 | not shipped (edge of about 4%) |
| hlm_clint_oadmet | 0.500 | 0.531 | 0.451 | 0.075 | 0.90 | not shipped (not significant) |
| caco2_efflux_oadmet | 0.407 | 0.438 | 0.583 | 0.092 | 0.90 | not shipped (tests disagree) |
| caco2_papp_oadmet | 0.496 | 0.538 | 0.531 | 0.446 | 0.90 to 0.91 | not shipped (no evidence of benefit) |

Notes:

- The p-values are not corrected for seven endpoints. KSOL (0.005) is the weakest of the three shipped ones and would
  still pass a Bonferroni cut of 0.007.
- Absolute accuracy is modest (R2 0.55 to 0.87 for the shipped three). These are triage estimates, not measurements.
- MPPB has only 262 test compounds, and its intervals are conservative (coverage above target). KSOL's intervals are
  slightly narrow (0.88 against 0.90).
- Not shipping means not published to the registry manifest. The trained bundles are kept on the training host.
- A model is shipped by publishing its bundle (admet.registry.publish.publish) into the registry. Publish only the three
  endpoints above for the preview.
- CYP endpoints and AqSolDB remain blocked by the licence gate.

## The preview registry (built 2026-12-04)

The training registry on the Lambda box (`~/metis-v1-storage/train`, `manifest.json` with all seven endpoints) is never
served. The preview registry holds only the three shipped endpoints and is built from it by
`scripts/build_preview_registry.py` (it copies the three bundles, re-hashes each one's weights against the manifest, and
replaces the destination only if everything matches):

```
python scripts/build_preview_registry.py --src ~/metis-v1-storage/train --dst ~/metis-v1-storage/registry_preview
```

Result on Lambda: `~/metis-v1-storage/registry_preview/` (79 MB: `manifest.json` and `artifacts/{logd,ksol,mppb}_oadmet/v1`,
20 members each). Checked there with the training Python environment, CPU only:

- the three weight hashes match the manifest, and `FileModelRegistry.list_models()` lists exactly the three endpoints;
- a 20-member prediction for aspirin ran for each endpoint (LogD -3.87 with interval -4.98 to -2.76; KSOL 2.78 with interval 1.07 to 4.48 in the model's log10 units; MPPB 1.63 with interval 0.27 to 2.99), taking about 2 s per compound after the model load. These values are only a sanity check that the models load and answer in a plausible range, not a validation.

Not checked: the same load inside the Docker image (the image has never been built; the torch and chemprop pins are not
known to match the training environment, `IMAGE_AND_CI.md` section 7), and the database rows (`admet.registry.sync_db`
writes them at deploy time).

**To put them in the image:** copy `manifest.json` and `artifacts/` from the preview registry into `admet/registry/` of the
release checkout before `docker compose build` (`admet/registry/artifacts/` is git-ignored on purpose: the weights are not
committed, and `.dockerignore` does not exclude `admet/`). The training registry must never be copied there.
