#!/usr/bin/env bash
# Applies the migrations to a throwaway local database and runs the SQL checks.
# Connection comes from the standard libpq variables, e.g.:
#   PGHOST=/tmp PGPORT=54329 PGUSER=postgres supabase/tests/run_local.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DB="dealpilot_migration_test_$$"
psql -d postgres -qc "create database $DB" >/dev/null
trap 'psql -d postgres -qc "drop database if exists $DB" >/dev/null' EXIT
psql -d "$DB" -q -v ON_ERROR_STOP=1 -f "$DIR/tests/local_supabase_stub.sql"
for file in "$DIR"/migrations/*.sql; do
    psql -d "$DB" -q -v ON_ERROR_STOP=1 -f "$file"
done
psql -d "$DB" -q -v ON_ERROR_STOP=1 -tA -f "$DIR/tests/rls_checks.sql"
