#!/bin/bash
# Tests for attach-dataset.sh and add-batch.sh. Uses throwaway datasets, dropped at the end;
# existing ones are never changed. Runs in the `db` container:
#   docker compose exec -T db /admin/test-scripts.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ADMIN="${POSTGRES_USER:-postgres}"
DATASETS_DIR="${DATASETS_DIR:-/datasets}"
T="$(mktemp -d)"
failures=0

q() { psql -X -qtA -U "$ADMIN" -d "$1" -c "$2" 2>&1; }
reader() { psql -X -qtA -U "$ADMIN" -d "$1" -c "SET ROLE reader; SET default_transaction_read_only = off; $2" 2>&1; }
databases() { q postgres "SELECT string_agg(datname, ' ' ORDER BY datname) FROM pg_database"; }
attach() { bash "$HERE/attach-dataset.sh" "$@" 2>&1; }
cleanup() {
  rm -rf "$T"
  for d in $(q postgres "SELECT datname FROM pg_database WHERE datname LIKE 'ds\_selftest\_%'"); do dropdb -U "$ADMIN" "$d"; done
}
trap cleanup EXIT
check() { # what, actual, expected part
  if [[ "$2" == *"$3"* ]]; then echo "ok    $1"; else echo "FAIL  $1: expected '$3', got '$2'"; failures=$((failures + 1)); fi
}
same() { if [[ "$2" == "$3" ]]; then echo "ok    $1"; else echo "FAIL  $1: expected '$3', got '$2'"; failures=$((failures + 1)); fi; }
refused() { if [[ "$2" != 0 ]]; then echo "ok    $1"; else echo "FAIL  $1: it succeeded"; failures=$((failures + 1)); fi; }

start="$(databases)"

# ---------------------------------------------------------------- attach-dataset.sh
for name in "" Caps 1abc a-b "a;drop"; do
  out="$(attach "$name" <<< "CREATE TABLE t (a int);")"; same "the name '$name' is refused" "$?" 1
done
same "a refused name creates nothing" "$(databases)" "$start"

# What a dump from another server can contain: an owner we don't have, grants, and a data line
# that looks like a command the script removes.
cat > "$T/good.sql" <<'SQL'
\connect somewhere_else
SET transaction_timeout = 0;
CREATE TABLE public.notes (id integer, body text);
ALTER TABLE public.notes OWNER TO somebody_else;
GRANT ALL ON SCHEMA public TO PUBLIC;
GRANT ALL ON TABLE public.notes TO PUBLIC;
COPY public.notes (id, body) FROM stdin;
1	first
2	GRANT me patience;
\.
SQL
out="$(attach selftest_good < "$T/good.sql")"; same "a dump from another server loads" "$?" 0
check "it says what it attached" "$out" "with 1 tables"
same "every data row is kept as it was" "$(reader ds_selftest_good 'SELECT count(*) FROM notes')" 2
same "a data row that looks like a command is kept" "$(reader ds_selftest_good 'SELECT body FROM notes WHERE id = 2')" "GRANT me patience;"
check "the app can't write to it" "$(reader ds_selftest_good "INSERT INTO notes VALUES (3, 'x')")" "permission denied"
check "the app can't create a table in it" "$(reader ds_selftest_good 'CREATE TABLE t (a int)')" "permission denied"
same "the role that owns the history can't open it" \
  "$(q postgres "SELECT has_database_privilege('app_user', 'ds_selftest_good', 'CONNECT')")" f

out="$(attach selftest_good <<< "CREATE TABLE other (a int);")"; same "a name already in use is refused" "$?" 1
check "and the reason is given" "$out" "already attached"
same "and the first dataset is unchanged" "$(reader ds_selftest_good 'SELECT count(*) FROM notes')" 2

out="$(attach selftest_broken <<< "CREATE TABLE t (a int); INSERT INTO t VALUES ('not a number');")"
refused "a dump that fails part-way is refused" "$?"
check "and the message says nothing was kept" "$out" "Nothing was kept"
same "and no half-made dataset is left" "$(q postgres "SELECT count(*) FROM pg_database WHERE datname = 'ds_selftest_broken'")" 0
out="$(attach selftest_super <<< "CREATE TABLE t (a int); CREATE ROLE intruder SUPERUSER;")"
refused "a dump can't use administrator rights" "$?"
same "and no role is created" "$(q postgres "SELECT count(*) FROM pg_roles WHERE rolname = 'intruder'")" 0
out="$(attach selftest_empty < /dev/null)"; same "an empty dump is refused" "$?" 1

pg_dump -U "$ADMIN" -Fc ds_selftest_good > "$T/good.dump"
out="$(attach selftest_custom < "$T/good.dump")"; same "pg_dump's custom format loads" "$?" 0
same "with the same rows" "$(reader ds_selftest_custom 'SELECT count(*) FROM notes')" 2

# ---------------------------------------------------------------- add-batch.sh
DB=ds_selftest_music
createdb -U "$ADMIN" "$DB"
psql -X -q -v ON_ERROR_STOP=1 -U "$ADMIN" -d "$DB" -f "$DATASETS_DIR/music/music.sql" > /dev/null
COUNTS="SELECT concat_ws(' ', (SELECT count(*) FROM artists), (SELECT count(*) FROM tracks), (SELECT count(*) FROM plays))"
TOP="SELECT a.name || ' ' || count(*) FROM plays p JOIN tracks t ON t.id = p.track_id JOIN artists a ON a.id = t.artist_id
     JOIN listeners l ON l.id = p.listener_id WHERE l.handle = 'asha_commutes' AND p.played_at >= now() - interval '2 days'
     GROUP BY a.name ORDER BY count(*) DESC, a.name LIMIT 1"
read -r artists tracks plays <<< "$(q $DB "$COUNTS")"
same "before the batch, two artists tie on 6 plays in the last two days" "$(q $DB "$TOP")" "Kites Orchestra 6"
out="$(BATCH_DB=$DB bash "$HERE/add-batch.sh" 2>&1)"; same "the batch is added" "$?" 0
after="$(q $DB "$COUNTS")"
same "it adds 1 artist, 6 tracks and 40 plays" "$after" "$((artists + 1)) $((tracks + 6)) $((plays + 40))"
same "the new artist is now the most played" "$(q $DB "$TOP")" "Wild Tides 15"
out="$(BATCH_DB=$DB bash "$HERE/add-batch.sh" 2>&1)"; same "adding it twice is refused" "$?" 1
same "and changes nothing" "$(q $DB "$COUNTS")" "$after"

cleanup
same "no test dataset is left behind" "$(databases)" "$start"
[[ $failures == 0 ]] && echo "All passed." || { echo "$failures failed."; exit 1; }
