#!/bin/bash
# Attach a PostgreSQL dump as a new, read-only dataset. Runs inside the `db` container:
#
#   docker compose exec -T db /admin/attach-dataset.sh mydata < /any/path/dump.sql
#   docker compose exec db /admin/attach-dataset.sh pagila        # the bundled example
#
# Takes plain SQL or pg_dump's custom format, on standard input. All or nothing: if anything
# fails, the half-made database is dropped.
#
# The dump runs as `loader`, a role that owns only the new database, not as the superuser.
# These lines are left out, because they belong to the server the dump came from and would
# fail or do harm here: owners, grants, psql commands (\connect, \restrict, \! ...),
# CREATE/ALTER DATABASE, and the setting transaction_timeout (Postgres 17+).
set -euo pipefail

fail() { echo "attach-dataset: $*" >&2; exit 1; }
DATASETS_DIR="${DATASETS_DIR:-/datasets}"
PSQL=(psql -X -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}")

name="${1:-}"
[[ "$name" =~ ^[a-z][a-z0-9_]{0,40}$ ]] ||
  fail "give a name made of lowercase letters, digits and _, starting with a letter, e.g. mydata"
database="ds_$name"
[[ -z "$("${PSQL[@]}" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$database'")" ]] ||
  fail "a dataset called '$name' is already attached. Choose another name. Nothing was changed."

work="$(mktemp -d)"
created=""
finish() {
  status=$?
  rm -rf "$work"
  if [[ $status -ne 0 && -n "$created" ]]; then
    "${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS $database" >/dev/null 2>&1 || true
    echo "attach-dataset: the dump could not be loaded (see the error above). Nothing was kept." >&2
  fi
}
trap finish EXIT

if [[ "$name" == pagila && -t 0 ]] || [[ "${2:-}" == --bundled ]]; then
  cat "$DATASETS_DIR/pagila/pagila-schema.sql" "$DATASETS_DIR/pagila/pagila-data.sql" > "$work/dump"
else
  [[ ! -t 0 ]] || fail "send the dump on standard input: docker compose exec -T db /admin/attach-dataset.sh $name < dump.sql"
  cat > "$work/dump"
  # `pagila` with nothing on standard input (exec -T) also means the bundled example
  if [[ ! -s "$work/dump" && "$name" == pagila ]]; then
    cat "$DATASETS_DIR/pagila/pagila-schema.sql" "$DATASETS_DIR/pagila/pagila-data.sql" > "$work/dump"
  fi
fi
[[ -s "$work/dump" ]] || fail "the dump is empty"

if [[ "$(head -c 5 "$work/dump")" == PGDMP ]]; then
  pg_restore --no-owner --no-acl -f "$work/plain.sql" "$work/dump"
  mv "$work/plain.sql" "$work/dump"
fi

# Filter line by line, but never inside COPY data.
awk '
  copying            { print; if ($0 == "\\.") copying = 0; next }
  /^COPY .* FROM stdin/                                      { copying = 1; print; next }
  /^\\/                                                      { next }
  /^ALTER .* OWNER TO .*;[ \t\r]*$/                          { next }
  /^(GRANT|REVOKE|ALTER DEFAULT PRIVILEGES) .*;[ \t\r]*$/    { next }
  /^(CREATE|ALTER|DROP) DATABASE .*;[ \t\r]*$/               { next }
  /^(CREATE|DROP) SCHEMA (IF EXISTS )?public;[ \t\r]*$/      { next }
  /^COMMENT ON (SCHEMA public|EXTENSION) /                   { next }
  /^SET (transaction_timeout|SESSION AUTHORIZATION|ROLE)/    { next }
  { print }
' "$work/dump" > "$work/clean.sql"

"${PSQL[@]}" -d postgres <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'loader') THEN
    CREATE ROLE loader LOGIN;  -- no password: usable only through this container's local socket
  END IF;
END \$\$;
SQL
"${PSQL[@]}" -d postgres -c "CREATE DATABASE $database OWNER loader"
created=yes
"${PSQL[@]}" -d postgres -c "REVOKE ALL ON DATABASE $database FROM PUBLIC"

psql -X -q -v ON_ERROR_STOP=1 -U loader -d "$database" -f "$work/clean.sql" > /dev/null

tables="$("${PSQL[@]}" -d "$database" -tAc "SELECT count(*) FROM information_schema.tables
  WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")"
[[ "$tables" -gt 0 ]] || { echo "attach-dataset: the dump created no tables" >&2; exit 1; }

"${PSQL[@]}" -d "$database" <<SQL
DO \$\$ DECLARE s text; BEGIN
  FOR s IN SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO reader', s);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO reader', s);
  END LOOP;
END \$\$;
ANALYZE;
SQL
# Last, so the app can't see the dataset before it is complete.
"${PSQL[@]}" -d postgres -c "GRANT CONNECT ON DATABASE $database TO reader"

echo "Attached '$name' with $tables tables and views. Reload the page to pick it."
