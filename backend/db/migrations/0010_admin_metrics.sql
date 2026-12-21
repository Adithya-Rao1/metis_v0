-- Owner dashboard metrics: two SECURITY DEFINER functions that return counts and account facts only.
-- They are owned by a NEW narrow role, metis_admin_reader (BYPASSRLS, no login), whose SELECT grants are column-level
-- and exclude every content column (names, structures, labels, values, notes), so a bug here cannot expose content.
-- metis_auth (reachable by anonymous traffic) gets no new privilege.
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'metis_admin_reader') THEN
    CREATE ROLE metis_admin_reader NOLOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION BYPASSRLS;
  END IF;
END $$;
GRANT USAGE ON SCHEMA public TO metis_admin_reader;
GRANT SELECT (id, email_lower, email_verified_at, tier, created_at, deleted_at) ON app_user TO metis_admin_reader;
GRANT SELECT (owner_id, created_at) ON project, compound TO metis_admin_reader;
GRANT SELECT (owner_id, endpoint, created_at) ON prediction TO metis_admin_reader;
GRANT SELECT (owner_id, kind, state, created_at) ON job TO metis_admin_reader;

-- Per-user activity for live (not deleted) accounts; called only by the two functions below.
CREATE FUNCTION admin_user_activity()
RETURNS TABLE (owner_id uuid, projects bigint, compounds bigint, predictions bigint, last_active timestamptz)
LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
  WITH p AS (SELECT t.owner_id, count(*) AS n, max(t.created_at) AS at FROM project t GROUP BY t.owner_id),
       c AS (SELECT t.owner_id, count(*) AS n, max(t.created_at) AS at FROM compound t GROUP BY t.owner_id),
       x AS (SELECT t.owner_id, count(*) AS n, max(t.created_at) AS at FROM prediction t GROUP BY t.owner_id),
       j AS (SELECT t.owner_id, max(t.created_at) AS at FROM job t GROUP BY t.owner_id)
  SELECT u.id, coalesce(p.n, 0), coalesce(c.n, 0), coalesce(x.n, 0), greatest(p.at, c.at, x.at, j.at)
    FROM app_user u
    LEFT JOIN p ON p.owner_id = u.id LEFT JOIN c ON c.owner_id = u.id
    LEFT JOIN x ON x.owner_id = u.id LEFT JOIN j ON j.owner_id = u.id
   WHERE u.deleted_at IS NULL
$$;
REVOKE ALL ON FUNCTION admin_user_activity() FROM PUBLIC;
ALTER FUNCTION admin_user_activity() OWNER TO metis_admin_reader;

CREATE FUNCTION admin_overview() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
  WITH u AS (SELECT tier, email_verified_at, created_at FROM app_user WHERE deleted_at IS NULL),
       a AS (SELECT * FROM admin_user_activity()),
       days AS (SELECT d::date AS day FROM generate_series(
                  (now() AT TIME ZONE 'UTC')::date - 29, (now() AT TIME ZONE 'UTC')::date, interval '1 day') d)
  SELECT jsonb_build_object(
    'accounts_total', (SELECT count(*) FROM u),
    'accounts_verified', (SELECT count(*) FROM u WHERE email_verified_at IS NOT NULL),
    'accounts_by_tier', (SELECT jsonb_build_object('free', count(*) FILTER (WHERE tier = 'free'),
                                                   'edu', count(*) FILTER (WHERE tier = 'edu'),
                                                   'paid', count(*) FILTER (WHERE tier = 'paid')) FROM u),
    'signups_by_day', (SELECT jsonb_agg(jsonb_build_object('day', days.day, 'count', n) ORDER BY days.day)
                         FROM days CROSS JOIN LATERAL
                              (SELECT count(*) AS n FROM u WHERE (u.created_at AT TIME ZONE 'UTC')::date = days.day) s),
    'active_users_7d', (SELECT count(*) FROM a WHERE last_active >= now() - interval '7 days'),
    'active_users_30d', (SELECT count(*) FROM a WHERE last_active >= now() - interval '30 days'),
    'projects_total', (SELECT coalesce(sum(projects), 0)::bigint FROM a),
    'compounds_total', (SELECT coalesce(sum(compounds), 0)::bigint FROM a),
    'predictions_total', (SELECT coalesce(sum(predictions), 0)::bigint FROM a),
    'predictions_by_endpoint', (SELECT coalesce(jsonb_object_agg(endpoint, n), '{}'::jsonb)
                                  FROM (SELECT x.endpoint, count(*) AS n FROM prediction x
                                          JOIN a ON a.owner_id = x.owner_id GROUP BY x.endpoint) e),
    'jobs_by_kind_state_30d', (SELECT coalesce(jsonb_agg(jsonb_build_object('kind', kind, 'state', state, 'count', n)
                                                          ORDER BY kind, state), '[]'::jsonb)
                                 FROM (SELECT j.kind, j.state, count(*) AS n FROM job j
                                         JOIN a ON a.owner_id = j.owner_id
                                        WHERE j.created_at >= now() - interval '30 days'
                                        GROUP BY j.kind, j.state) k)
  )
$$;
REVOKE ALL ON FUNCTION admin_overview() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_overview() TO metis_app;
ALTER FUNCTION admin_overview() OWNER TO metis_admin_reader;

CREATE FUNCTION admin_users()
RETURNS TABLE (email text, joined_at timestamptz, email_verified boolean, tier text,
               projects bigint, compounds bigint, predictions bigint, last_active timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
  SELECT u.email_lower, u.created_at, u.email_verified_at IS NOT NULL, u.tier,
         a.projects, a.compounds, a.predictions, a.last_active
    FROM app_user u JOIN admin_user_activity() a ON a.owner_id = u.id
   ORDER BY u.created_at DESC, u.id
$$;
REVOKE ALL ON FUNCTION admin_users() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_users() TO metis_app;
ALTER FUNCTION admin_users() OWNER TO metis_admin_reader;
