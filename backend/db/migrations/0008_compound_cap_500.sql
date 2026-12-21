-- Per-project compound cap raised from 10 to 500 (keep in step with MAX_COMPOUNDS in backend/schemas/contracts.py).
CREATE OR REPLACE FUNCTION enforce_compound_cap() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.project_id = NEW.project_id THEN RETURN NEW; END IF;
  PERFORM pg_advisory_xact_lock(hashtext(NEW.project_id::text));
  IF (SELECT count(*) FROM public.compound c WHERE c.project_id = NEW.project_id AND c.id <> NEW.id) >= 500 THEN
    RAISE EXCEPTION 'compound cap (500) reached for project' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
