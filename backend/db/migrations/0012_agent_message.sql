-- Instructions a user queues for their agent from the website; the agent reads them through the MCP tool get_user_messages.
CREATE TABLE agent_message (
  id           bigserial PRIMARY KEY,
  owner_id     uuid NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
  body         text NOT NULL CHECK (length(body) BETWEEN 1 AND 2000),
  created_at   timestamptz NOT NULL DEFAULT now(),
  delivered_at timestamptz
);
CREATE INDEX ON agent_message (owner_id, id);
ALTER TABLE agent_message ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_message FORCE ROW LEVEL SECURITY;
CREATE POLICY agent_message_owner ON agent_message USING (owner_id = current_user_id()) WITH CHECK (owner_id = current_user_id());
GRANT SELECT, INSERT ON agent_message TO metis_app;
GRANT UPDATE (delivered_at) ON agent_message TO metis_app;
GRANT USAGE ON SEQUENCE agent_message_id_seq TO metis_app;
