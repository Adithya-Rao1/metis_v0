-- Every ranking a user saves is kept as a snapshot: the config, the effective scoring ranges and each compound's result.
CREATE TABLE ranking_run (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id   uuid NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  project_id uuid NOT NULL,
  config     jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) < 16384),
  ranges     jsonb NOT NULL CHECK (jsonb_typeof(ranges) = 'object' AND pg_column_size(ranges) < 8192),
  results    jsonb NOT NULL CHECK (jsonb_typeof(results) = 'array' AND pg_column_size(results) < 262144),
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (project_id, owner_id) REFERENCES project(id, owner_id) ON DELETE CASCADE
);
CREATE INDEX ON ranking_run (project_id, created_at DESC);
CREATE INDEX ON ranking_run (owner_id);
ALTER TABLE ranking_run ENABLE ROW LEVEL SECURITY;
ALTER TABLE ranking_run FORCE ROW LEVEL SECURITY;
CREATE POLICY ranking_run_owner ON ranking_run USING (owner_id = current_user_id()) WITH CHECK (owner_id = current_user_id());
GRANT SELECT, INSERT, DELETE ON ranking_run TO metis_app;
