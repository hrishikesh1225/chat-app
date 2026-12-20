#!/bin/bash
# Add the demo's week of new listening to the music dataset, once. Runs in the `db` container:
#   docker compose exec db /admin/add-batch.sh
set -euo pipefail
PSQL=(psql -X -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "${BATCH_DB:-ds_music}")

if [[ -n "$("${PSQL[@]}" -tAc "SELECT 1 FROM artists WHERE id = 251")" ]]; then
  echo "add-batch: the demo batch was already added. Nothing was changed." >&2
  exit 1
fi
"${PSQL[@]}" -f "${DATASETS_DIR:-/datasets}/music/add_batch.sql"
echo "Added 1 artist (Wild Tides), 6 tracks and 40 plays from the last 2 days."
