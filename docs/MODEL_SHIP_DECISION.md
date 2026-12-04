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
- A model is shipped by publishing its bundle (ml.registry.publish.publish) into the registry. Publish only the three
  endpoints above for the preview.
- CYP endpoints and AqSolDB remain blocked by the licence gate.
