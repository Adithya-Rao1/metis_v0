# Benchmark plan: scoring function, ADMET, QSAR

Protocols are fixed before any model is tuned, and every result is published whether it wins or loses.

## Scoring function (working name: Metis-SF)

Vina's pose search and cost stay. A small correction is added to Vina's score for each pose, computed from the same atom-pair contacts Vina already evaluates, so it adds one pass over the pose and parallelizes like Vina.

| Component | Purpose |
|---|---|
| Vina terms | Baseline score and pose search |
| Learned pair-contact correction | Fix Vina's weakest terms (desolvation, hydrogen bonds, metals) |
| Ligand strain term | Penalize poses the ligand cannot hold |
| Uncertainty output | Say when the correction should not be trusted |

Training uses PDBbind CleanSplit or LP-PDBBind only. Baselines are Vina, Vinardo, Δ-Vina RF20, GNINA and Glide's published numbers.

| Benchmark | Measures |
|---|---|
| CASF-2016 | Scoring, ranking, docking, screening power |
| LIT-PCBA | Screening on 15 targets, EF1% and BEDROC with intervals |
| PoseBusters | Pose validity |
| Blog 1 and Blog 4 sets | Our own screens, rerun with identical settings |

Decision rule: a result counts only if it holds on the out-of-distribution split, where Vina has beaten ML scoring functions in other work.

## ADMET

Run the TDC ADMET benchmark group exactly as specified: its 22 tasks, the official scaffold splits, five seeds, the official metric per task. Compare against the current public leaderboard values and ADMET-AI, measured by us on the same splits. Also report interval coverage and width, which ADMET-AI does not provide.

## QSAR

Each ChEMBL target is split by scaffold and by time. Baselines are a fingerprint random forest, a fingerprint XGBoost model and a single Chemprop model. Metrics are RMSE, rank correlation and interval coverage, each with confidence intervals.

## Order

1. TDC harness and baselines.
2. Scoring-function training set and a CASF-2016 baseline.
3. First Metis-SF candidate.
4. Blog 1 rerun.
