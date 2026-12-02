-- SafeNest F4 schema · matches design-doc Table 51

CREATE TABLE users (
  user_id BIGSERIAL PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('owner','device_team','staff')),
  status TEXT DEFAULT 'active',
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE houses (
  house_id TEXT PRIMARY KEY,
  owner_id BIGINT REFERENCES users(user_id),
  name TEXT,
  address_line TEXT, city TEXT, state TEXT, zip TEXT,
  lat DOUBLE PRECISION, lng DOUBLE PRECISION,
  timezone TEXT DEFAULT 'America/Los_Angeles',
  status TEXT DEFAULT 'active',
  version INT DEFAULT 1,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX houses_latlng_idx ON houses(lat, lng);

CREATE TABLE rooms (
  room_id TEXT PRIMARY KEY,
  house_id TEXT REFERENCES houses(house_id) ON DELETE CASCADE,
  name TEXT, type TEXT,
  floor INT, x INT, y INT, w INT, h INT,
  audio_on BOOL DEFAULT false, camera_on BOOL DEFAULT false,
  sensitivity INT DEFAULT 3,
  version INT DEFAULT 1
);

CREATE TABLE devices (
  device_id TEXT PRIMARY KEY,
  house_id TEXT REFERENCES houses(house_id),
  room_id TEXT REFERENCES rooms(room_id),
  type TEXT, model TEXT, serial TEXT UNIQUE,
  status TEXT DEFAULT 'registered',
  pos_x INT, pos_y INT,
  last_seen TIMESTAMPTZ,
  firmware TEXT
);
CREATE INDEX devices_house_status_idx ON devices(house_id, status);

CREATE TABLE alerts (
  alert_id TEXT PRIMARY KEY,
  house_id TEXT NOT NULL,
  device_id TEXT,
  rule_id BIGINT,
  model_id BIGINT,
  event_type TEXT,
  severity TEXT,
  confidence NUMERIC(3,2),
  status TEXT DEFAULT 'new',
  count INT DEFAULT 1,
  ack_by BIGINT,
  clip_ref TEXT,
  version INT DEFAULT 1,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX alerts_house_created_idx ON alerts(house_id, created_at);

-- P24: idempotent event receipts
CREATE TABLE alert_event_receipts (
  event_id TEXT PRIMARY KEY,
  house_id TEXT NOT NULL,
  alert_id TEXT NOT NULL REFERENCES alerts(alert_id),
  result JSONB,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE audit_logs (
  log_id BIGSERIAL PRIMARY KEY,
  user_id BIGINT,
  action TEXT NOT NULL,
  entity TEXT,
  house_id TEXT,
  details JSONB,
  created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX audit_user_created_idx ON audit_logs(user_id, created_at);

-- Row-level security
--
-- IMPORTANT: RLS is bypassed by superusers and by a table's owner. The
-- migrations and backups run as the superuser `safenest`, so the service
-- must connect as a separate, non-superuser role or these policies are a
-- no-op. That role is created at the bottom of this file and is the role
-- named in PG_DSN for the data-service container.

CREATE OR REPLACE FUNCTION app_tenant_houses() RETURNS TEXT[] AS $$
  SELECT string_to_array(coalesce(current_setting('app.house_ids', true), ''), ',');
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION app_is_staff() RETURNS BOOLEAN AS $$
  SELECT coalesce(current_setting('app.role', true), '') = 'staff';
$$ LANGUAGE sql STABLE;

ALTER TABLE houses ENABLE ROW LEVEL SECURITY;
ALTER TABLE houses FORCE ROW LEVEL SECURITY;

CREATE POLICY houses_select ON houses FOR SELECT
  USING (app_is_staff() OR house_id = ANY(app_tenant_houses()));

-- A new house has an id the caller cannot already own, so INSERT is gated
-- on role rather than on house_id. The router also checks the role.
CREATE POLICY houses_insert ON houses FOR INSERT
  WITH CHECK (coalesce(current_setting('app.role', true), '') IN ('staff','owner'));

CREATE POLICY houses_update ON houses FOR UPDATE
  USING (app_is_staff() OR house_id = ANY(app_tenant_houses()))
  WITH CHECK (app_is_staff() OR house_id = ANY(app_tenant_houses()));

CREATE POLICY houses_delete ON houses FOR DELETE
  USING (app_is_staff());

ALTER TABLE alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE alerts FORCE ROW LEVEL SECURITY;

CREATE POLICY alerts_select ON alerts FOR SELECT
  USING (app_is_staff() OR house_id = ANY(app_tenant_houses()));

CREATE POLICY alerts_insert ON alerts FOR INSERT
  WITH CHECK (app_is_staff() OR house_id = ANY(app_tenant_houses()));

CREATE POLICY alerts_update ON alerts FOR UPDATE
  USING (app_is_staff() OR house_id = ANY(app_tenant_houses()))
  WITH CHECK (app_is_staff() OR house_id = ANY(app_tenant_houses()));

ALTER TABLE alert_event_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE alert_event_receipts FORCE ROW LEVEL SECURITY;

CREATE POLICY receipts_select ON alert_event_receipts FOR SELECT
  USING (app_is_staff() OR house_id = ANY(app_tenant_houses()));

CREATE POLICY receipts_insert ON alert_event_receipts FOR INSERT
  WITH CHECK (app_is_staff() OR house_id = ANY(app_tenant_houses()));

-- Service role: NOT a superuser and NOT the owner of these tables, so the
-- policies above are actually enforced against it.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'safenest_app') THEN
    CREATE ROLE safenest_app LOGIN PASSWORD 'safenest_app';
  END IF;
END
$$;
GRANT CONNECT ON DATABASE safenest TO safenest_app;
GRANT USAGE ON SCHEMA public TO safenest_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO safenest_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO safenest_app;
GRANT EXECUTE ON FUNCTION app_tenant_houses(), app_is_staff() TO safenest_app;
