CREATE SCHEMA IF NOT EXISTS melora;
CREATE TABLE IF NOT EXISTS melora.library (
 profile text PRIMARY KEY, credential text, revision text NOT NULL DEFAULT '',
 state bytea, updated_at timestamptz NOT NULL DEFAULT now()
);
