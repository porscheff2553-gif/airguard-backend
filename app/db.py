"""Neon Postgres connection pool and schema."""

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import DATABASE_URL

# min_size=0 and the connection check let Neon suspend when idle and recover afterwards.
# prepare_threshold=None keeps queries safe behind Neon's transaction-mode pooler.
pool = ConnectionPool(
    DATABASE_URL,
    min_size=0,
    max_size=5,
    timeout=20,
    open=False,
    check=ConnectionPool.check_connection,
    kwargs={"row_factory": dict_row, "prepare_threshold": None},
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS preferences (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  age INTEGER NOT NULL DEFAULT 34 CHECK (age BETWEEN 1 AND 120),
  outdoor_hours DOUBLE PRECISION NOT NULL DEFAULT 4 CHECK (outdoor_hours BETWEEN 0 AND 24),
  sensitivity TEXT NOT NULL DEFAULT 'standard' CHECK (sensitivity IN ('conservative', 'standard', 'relaxed')),
  haptic TEXT NOT NULL DEFAULT 'vibration' CHECK (haptic IN ('vibration', 'led', 'both')),
  device_connected BOOLEAN NOT NULL DEFAULT FALSE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE preferences ADD COLUMN IF NOT EXISTS units TEXT NOT NULL DEFAULT 'metric'
  CHECK (units IN ('metric', 'imperial'));

CREATE TABLE IF NOT EXISTS readings (
  id BIGSERIAL PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  recorded_at TIMESTAMPTZ NOT NULL,
  pm25 DOUBLE PRECISION NOT NULL CHECK (pm25 BETWEEN 0 AND 2000),
  heart_rate INTEGER CHECK (heart_rate BETWEEN 1 AND 300)
);
ALTER TABLE readings ADD COLUMN IF NOT EXISTS dose_rate DOUBLE PRECISION;
ALTER TABLE readings ADD COLUMN IF NOT EXISTS battery INTEGER CHECK (battery BETWEEN 0 AND 100);
ALTER TABLE readings ADD COLUMN IF NOT EXISTS location TEXT;
CREATE INDEX IF NOT EXISTS idx_readings_user_time ON readings (user_id, recorded_at DESC);

CREATE TABLE IF NOT EXISTS alerts (
  id BIGSERIAL PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  reading_id BIGINT REFERENCES readings(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL,
  pm25 DOUBLE PRECISION NOT NULL,
  level TEXT NOT NULL,
  reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_user_time ON alerts (user_id, created_at DESC);

-- Upgrade tables created by API v1, which stored timestamps as TEXT and numbers as REAL.
DO $$
DECLARE c RECORD;
BEGIN
  FOR c IN
    SELECT table_name, column_name, data_type FROM information_schema.columns
    WHERE table_schema = current_schema()
      AND ((table_name, column_name) IN (('users', 'created_at'), ('preferences', 'updated_at'),
                                         ('readings', 'recorded_at'), ('alerts', 'created_at'))
             AND data_type = 'text'
        OR (table_name, column_name) IN (('preferences', 'outdoor_hours'), ('readings', 'pm25'), ('alerts', 'pm25'))
             AND data_type = 'real')
  LOOP
    IF c.data_type = 'text' THEN
      EXECUTE format('ALTER TABLE %I ALTER COLUMN %I TYPE TIMESTAMPTZ USING %I::timestamptz',
                     c.table_name, c.column_name, c.column_name);
    ELSE
      EXECUTE format('ALTER TABLE %I ALTER COLUMN %I TYPE DOUBLE PRECISION USING %I::numeric::double precision',
                     c.table_name, c.column_name, c.column_name);
    END IF;
  END LOOP;
END $$;

UPDATE readings SET dose_rate = pm25 * 0.0007 * CASE
  WHEN heart_rate IS NULL OR heart_rate <= 70 THEN 7.5
  WHEN heart_rate <= 100 THEN 15
  WHEN heart_rate <= 140 THEN 30
  ELSE 50 END
WHERE dose_rate IS NULL;
ALTER TABLE readings ALTER COLUMN dose_rate SET NOT NULL;
"""


def initialize() -> None:
    """Create or upgrade the schema. Safe to run on every start."""
    with pool.connection() as db:
        # Serialise overlapping starts, such as a Render zero-downtime deploy.
        db.execute("SELECT pg_advisory_xact_lock(7245501)")
        db.execute(SCHEMA)
