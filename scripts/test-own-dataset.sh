#!/bin/bash
# Attach a small dataset with unfamiliar names, run backend/tests/test_own_dataset.py on it,
# then remove it. Needs the app running. From the folder the README is in:
#   bash scripts/test-own-dataset.sh
set -uo pipefail
cd "$(dirname "$0")/.."
name="owntest_$$"
trap 'docker compose exec -T db dropdb -U postgres --if-exists --force "ds_$name" < /dev/null' EXIT
docker compose exec -T db /admin/attach-dataset.sh "$name" < backend/tests/own_dataset.sql || exit 1
docker compose run --rm -T -e OWN_DATASET="$name" backend pytest -q tests/test_own_dataset.py < /dev/null
