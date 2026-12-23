-- Scoped API tokens for agents and scripts. Only the SHA-256 of a token is stored; lookup before identity is known
-- goes through a SECURITY DEFINER function owned by metis_auth, like session_is_revoked.
CREATE TABLE api_token (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id     uuid NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
  token_hash   text NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  prefix       text NOT NULL CHECK (length(prefix) = 8),
  scopes       text[] NOT NULL CHECK (scopes <@ ARRAY['read','write','run'] AND cardinality(scopes) > 0),
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  last_used_at timestamptz,
  revoked_at   timestamptz
);
CREATE INDEX ON api_token (owner_id);
ALTER TABLE api_token ENABLE ROW LEVEL SECURITY;
ALTER TABLE api_token FORCE ROW LEVEL SECURITY;
CREATE POLICY api_token_owner ON api_token USING (owner_id = current_user_id()) WITH CHECK (owner_id = current_user_id());
GRANT SELECT, INSERT ON api_token TO metis_app;
GRANT UPDATE (revoked_at) ON api_token TO metis_app;
GRANT SELECT, UPDATE ON api_token TO metis_auth;

CREATE FUNCTION api_token_lookup(p_hash text) RETURNS TABLE (id uuid, owner_id uuid, scopes text[])
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
  UPDATE api_token SET last_used_at = now()
   WHERE token_hash = p_hash AND revoked_at IS NULL AND expires_at > now()
  RETURNING api_token.id, api_token.owner_id, api_token.scopes
$$;
REVOKE ALL ON FUNCTION api_token_lookup(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api_token_lookup(text) TO metis_app;
ALTER FUNCTION api_token_lookup(text) OWNER TO metis_auth;
