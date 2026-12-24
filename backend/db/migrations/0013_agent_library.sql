-- User-defined agent commands (served as MCP prompts) and knowledge notes (served as MCP resources and tools).
CREATE TABLE agent_command (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id    uuid NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  name        text NOT NULL CHECK (name ~ '^[a-z0-9_-]{1,40}$'),
  description text NOT NULL DEFAULT '' CHECK (length(description) <= 200),
  template    text NOT NULL CHECK (length(template) BETWEEN 1 AND 8000),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (owner_id, name)
);
CREATE TABLE agent_knowledge (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id   uuid NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  title      text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  body       text NOT NULL CHECK (length(body) BETWEEN 1 AND 50000),
  created_at timestamptz NOT NULL DEFAULT now()
);
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['agent_command','agent_knowledge'] LOOP
    EXECUTE format('CREATE INDEX ON %I (owner_id)', t);
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY %I ON %I USING (owner_id = current_user_id()) WITH CHECK (owner_id = current_user_id())', t || '_owner', t);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO metis_app', t);
  END LOOP;
END $$;
