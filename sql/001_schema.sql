CREATE SCHEMA IF NOT EXISTS sunstone;

CREATE TABLE IF NOT EXISTS sunstone.schema_migration (
    migration_name text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
