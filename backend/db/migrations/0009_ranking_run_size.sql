-- A saved ranking now holds up to 500 compounds (was 10): raise the results size limit to match.
ALTER TABLE ranking_run DROP CONSTRAINT ranking_run_results_check;
ALTER TABLE ranking_run ADD CONSTRAINT ranking_run_results_check
  CHECK (jsonb_typeof(results) = 'array' AND pg_column_size(results) < 4194304);
