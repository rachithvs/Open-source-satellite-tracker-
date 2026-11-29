-- PostGIS schema (used from Phase 3; Phases 0-2 run from YAML + cached elements).
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE agency (
  id serial PRIMARY KEY, code text UNIQUE NOT NULL, name text NOT NULL, country text, website text
);

CREATE TABLE mission (
  id serial PRIMARY KEY, slug text UNIQUE NOT NULL, name text NOT NULL,
  agency_id int REFERENCES agency(id), objectives text,
  status text CHECK (status IN ('planned','active','extended','ending','decommissioned')),
  website text, source_url text, verified_at timestamptz
);

CREATE TABLE satellite (
  id serial PRIMARY KEY, mission_id int REFERENCES mission(id), name text NOT NULL,
  norad_id int UNIQUE, cospar_id text UNIQUE, launch_date date, end_date date, status text,
  orbit_class text, orbit_regime text[], ltan time, repeat_cycle_days numeric,
  source_url text, verified_at timestamptz
);

CREATE TABLE orbit_element (
  id bigserial PRIMARY KEY, satellite_id int REFERENCES satellite(id), epoch timestamptz NOT NULL,
  omm jsonb, tle_line1 text, tle_line2 text, source text NOT NULL,
  fetched_at timestamptz NOT NULL DEFAULT now(),
  inclination_deg double precision, period_min double precision,
  apogee_km double precision, perigee_km double precision,
  UNIQUE (satellite_id, epoch, source)
);
CREATE INDEX ON orbit_element (satellite_id, epoch DESC);

CREATE TABLE instrument (
  id serial PRIMARY KEY, satellite_id int REFERENCES satellite(id), name text NOT NULL,
  category text NOT NULL, subcategory text, band text, footprint_model text NOT NULL,
  source_url text, verified_at timestamptz
);

CREATE TABLE observation_mode (
  id serial PRIMARY KEY, instrument_id int REFERENCES instrument(id), name text NOT NULL,
  swath_km double precision, resolution_m double precision,
  incidence_min_deg double precision, incidence_max_deg double precision,
  max_off_nadir_deg double precision, look_side text, day_night text,
  spectral_bands jsonb, is_default boolean DEFAULT false
);

CREATE TABLE data_product (
  id serial PRIMARY KEY, mission_id int REFERENCES mission(id), instrument_id int REFERENCES instrument(id),
  short_name text NOT NULL, title text, processing_level text, format text[],
  resolution_m double precision, temporal_res text, latency text,
  access_class text CHECK (access_class IN ('open','open_registration','restricted','commercial')),
  license text, portal_url text, docs_url text
);

CREATE TABLE product_endpoint (
  id serial PRIMARY KEY, data_product_id int REFERENCES data_product(id),
  kind text NOT NULL, base_url text NOT NULL, collection_id text NOT NULL, auth text
);

CREATE TABLE acquisition_plan (
  id bigserial PRIMARY KEY, satellite_id int REFERENCES satellite(id), mode text,
  start_time timestamptz, end_time timestamptz, orbit_direction text,
  footprint geography(Polygon, 4326), source_file text, ingested_at timestamptz DEFAULT now()
);
CREATE INDEX ON acquisition_plan USING gist (footprint);
CREATE INDEX ON acquisition_plan (start_time);

CREATE TABLE aoi (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid, name text,
  geom geography(Geometry, 4326) NOT NULL
);

CREATE TABLE pass_prediction (
  id bigserial PRIMARY KEY, query_hash text NOT NULL, satellite_id int REFERENCES satellite(id),
  mode_id int REFERENCES observation_mode(id), method text NOT NULL,
  t_start timestamptz, t_tca timestamptz, t_end timestamptz,
  max_elev_deg double precision, min_range_km double precision, incidence_deg double precision,
  direction text, sun_elev_deg double precision, usable boolean, marginal boolean,
  footprint geography(Polygon, 4326), element_epoch timestamptz NOT NULL
);
CREATE INDEX ON pass_prediction (query_hash);

-- Credentials and downloads (Phase 3)
CREATE TABLE user_credential (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL, provider text NOT NULL,
  kind text NOT NULL, ciphertext bytea NOT NULL, wrapped_dek bytea NOT NULL, hint text,
  expires_at timestamptz, last_test_ok boolean, last_tested_at timestamptz,
  UNIQUE (user_id, provider)
);

CREATE TABLE download_job (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL, mode text NOT NULL,
  aoi geography(Geometry, 4326), status text NOT NULL, created_at timestamptz DEFAULT now(),
  bytes_total bigint, bytes_done bigint
);

CREATE TABLE download_item (
  id bigserial PRIMARY KEY, job_id uuid REFERENCES download_job(id), provider text NOT NULL,
  granule_id text NOT NULL, href text NOT NULL, checksum text, bytes bigint, status text NOT NULL,
  attempts int DEFAULT 0, output_path text
);
