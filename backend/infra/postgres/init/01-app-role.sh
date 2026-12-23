#!/bin/bash
# Runs once, on first start of an empty data volume.
# Creates the runtime role the API and worker connect as. It does not own the
# schema and cannot bypass row-level security, so RLS policies always apply.
# Tables are created later by Alembic as POSTGRES_USER (the owner); default
# privileges grant the app role DML on them, but no DDL.
# Keep in sync with the `_app_role` fixture in tests/integration/conftest.py.
# Matches the entrypoint's own flags: the image sources (not executes) non-executable scripts.
set -Eeo pipefail

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_user="$APP_DB_USER" -v app_password="$APP_DB_PASSWORD" \
  -v owner="$POSTGRES_USER" <<'EOSQL'
CREATE ROLE :"app_user" LOGIN PASSWORD :'app_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
GRANT USAGE ON SCHEMA public TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";
EOSQL
