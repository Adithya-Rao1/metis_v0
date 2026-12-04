# qsarkit in Metis

Vendored from the owner's standalone toolkit (`~/qsar-toolkit`, version 0.1.0; `src/qsarkit` copied, tests in
`tests/qsarkit/`). Licensed MIT, Copyright (c) 2026 Adithya Rao (no LICENSE file existed upstream; the owner states MIT,
the copyright line is to be confirmed by the owner).

Changes made after vendoring (keep them if the package is re-synced):

- `workflow.load` / `predict` check the model file before unpickling (`trusted_model_file`: regular file, no symlink,
  owned by this user, not group/world-writable, optional sha256 digest). `predict` always returns the `pred`, `lo`,
  `hi`, `similarity`, `in_domain`, `nearest_training` and `nearest_similarity` (Tanimoto to the closest training structure) columns, also when no input structure could be read.
- `Config` gained `rf_trees`, `bootstrap_n`, `small_grids`, `n_jobs` (defaults keep the original behaviour);
  `models.make_model` / `tune` take `n_jobs`, `small` and fixed model parameters.
- `data.to_pactivity` turns non-numeric cells into NaN instead of raising.
- `conformal.SplitConformal.calibrate` uses the exact k-th smallest residual (the old quantile call was one rank high).
- `chembl`: target id, standard type and assay type are validated; requests go to https://www.ebi.ac.uk/chembl/api/data/
  only, never follow redirects, are size-capped and retry only network errors, 429 and 5xx (3 tries, 2 s steps; was
  8 tries with 10 s steps, also on 404); the record cap is exact.
- `report.make_report(..., attribution=)` prints a data attribution in the report and on the figures.
