CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA extensions;

CREATE SCHEMA IF NOT EXISTS combus;
SET search_path = combus, extensions, public;

CREATE TYPE service_mode AS ENUM ('assisted', 'self_service');
CREATE TYPE run_status   AS ENUM ('running', 'succeeded', 'failed', 'skipped_unchanged');

CREATE TABLE region (
  code  CHAR(2) PRIMARY KEY,
  name  TEXT    NOT NULL
);

CREATE TABLE commune (
  code         CHAR(5) PRIMARY KEY,
  region_code  CHAR(2) NOT NULL REFERENCES region(code),
  name         TEXT    NOT NULL
);
CREATE INDEX commune_region_idx ON commune(region_code);

CREATE TABLE brand (
  id        SMALLSERIAL PRIMARY KEY,
  name      TEXT NOT NULL UNIQUE,
  logo_url  TEXT
);

CREATE TABLE service (
  id    SMALLSERIAL PRIMARY KEY,
  name  TEXT NOT NULL UNIQUE
);

CREATE TABLE fuel_type (
  code  TEXT PRIMARY KEY,
  name  TEXT NOT NULL,
  unit  TEXT NOT NULL
);

CREATE TABLE station (
  code            TEXT PRIMARY KEY,
  brand_id        SMALLINT    NOT NULL REFERENCES brand(id),
  commune_code    CHAR(5)     NOT NULL REFERENCES commune(code),
  address         TEXT        NOT NULL,
  latitude        NUMERIC(10,7),
  longitude       NUMERIC(10,7),
  geog            geography(Point, 4326) GENERATED ALWAYS AS (
                    ST_SetSRID(ST_MakePoint(longitude::float8, latitude::float8), 4326)::geography
                  ) STORED,
  in_maintenance  BOOLEAN     NOT NULL DEFAULT false,
  opening_hours   TEXT,
  is_active       BOOLEAN     NOT NULL DEFAULT true,
  last_seen_at    TIMESTAMPTZ,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX station_brand_idx   ON station(brand_id);
CREATE INDEX station_commune_idx ON station(commune_code);
CREATE INDEX station_geog_idx    ON station USING GIST (geog);
CREATE INDEX station_active_idx  ON station(is_active) WHERE is_active;

CREATE TABLE station_service (
  station_code  TEXT     NOT NULL REFERENCES station(code) ON DELETE CASCADE,
  service_id    SMALLINT NOT NULL REFERENCES service(id),
  PRIMARY KEY (station_code, service_id)
);
CREATE INDEX station_service_service_idx ON station_service(service_id);

CREATE TABLE station_charger (
  id               BIGSERIAL PRIMARY KEY,
  station_code     TEXT NOT NULL REFERENCES station(code) ON DELETE CASCADE,
  has_cable        BOOLEAN,
  current_type     TEXT,
  connector_type   TEXT,
  power_kw         NUMERIC(6,1),
  connector_count  SMALLINT
);
CREATE INDEX station_charger_station_idx ON station_charger(station_code);

CREATE TABLE station_price (
  station_code       TEXT          NOT NULL REFERENCES station(code) ON DELETE CASCADE,
  fuel_code          TEXT          NOT NULL REFERENCES fuel_type(code),
  service_mode       service_mode  NOT NULL,
  price              NUMERIC(10,3) NOT NULL CHECK (price > 0),
  source_updated_at  TIMESTAMPTZ   NOT NULL,
  raw_fuel_code      TEXT          NOT NULL,
  PRIMARY KEY (station_code, fuel_code, service_mode)
);
CREATE INDEX station_price_fuel_idx ON station_price(fuel_code, service_mode, price);

CREATE TABLE station_price_history (
  station_code       TEXT          NOT NULL REFERENCES station(code) ON DELETE RESTRICT,
  fuel_code          TEXT          NOT NULL REFERENCES fuel_type(code),
  service_mode       service_mode  NOT NULL,
  price              NUMERIC(10,3) NOT NULL CHECK (price > 0),
  source_updated_at  TIMESTAMPTZ   NOT NULL,
  PRIMARY KEY (station_code, fuel_code, service_mode, source_updated_at)
);

CREATE TABLE ingestion_run (
  id                    BIGSERIAL PRIMARY KEY,
  started_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at           TIMESTAMPTZ,
  status                run_status  NOT NULL DEFAULT 'running',
  payload_sha256        CHAR(64),
  stations_seen         INTEGER,
  stations_invalid      INTEGER,
  stations_deactivated  INTEGER,
  prices_upserted       INTEGER,
  prices_changed        INTEGER,
  error_message         TEXT
);
CREATE INDEX ingestion_run_status_started_idx ON ingestion_run(status, started_at DESC);

CREATE TABLE ingestion_error (
  id            BIGSERIAL PRIMARY KEY,
  run_id        BIGINT NOT NULL REFERENCES ingestion_run(id) ON DELETE CASCADE,
  station_code  TEXT,
  severity      TEXT   NOT NULL DEFAULT 'error' CHECK (severity IN ('error', 'warning')),
  detail        TEXT   NOT NULL
);
CREATE INDEX ingestion_error_run_idx ON ingestion_error(run_id);

CREATE TABLE schema_migration (
  name        TEXT PRIMARY KEY,
  applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE VIEW v_station_price AS
SELECT p.*,
       p.source_updated_at < now() - interval '30 days' AS is_stale
FROM station_price p;

ALTER TABLE region                ENABLE ROW LEVEL SECURITY;
ALTER TABLE commune               ENABLE ROW LEVEL SECURITY;
ALTER TABLE brand                 ENABLE ROW LEVEL SECURITY;
ALTER TABLE service               ENABLE ROW LEVEL SECURITY;
ALTER TABLE fuel_type             ENABLE ROW LEVEL SECURITY;
ALTER TABLE station               ENABLE ROW LEVEL SECURITY;
ALTER TABLE station_service       ENABLE ROW LEVEL SECURITY;
ALTER TABLE station_charger       ENABLE ROW LEVEL SECURITY;
ALTER TABLE station_price         ENABLE ROW LEVEL SECURITY;
ALTER TABLE station_price_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_run         ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_error       ENABLE ROW LEVEL SECURITY;
ALTER TABLE schema_migration      ENABLE ROW LEVEL SECURITY;
