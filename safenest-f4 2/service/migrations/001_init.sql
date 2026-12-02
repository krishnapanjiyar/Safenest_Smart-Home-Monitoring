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
ALTER TABLE houses ENABLE ROW LEVEL SECURITY;
CREATE POLICY houses_tenant ON houses USING (
  house_id = ANY(string_to_array(current_setting('app.house_ids', true), ','))
  OR current_setting('app.role', true) = 'staff'
);

ALTER TABLE alerts ENABLE ROW LEVEL SECURITY;
CREATE POLICY alerts_tenant ON alerts USING (
  house_id = ANY(string_to_array(current_setting('app.house_ids', true), ','))
  OR current_setting('app.role', true) = 'staff'
);
