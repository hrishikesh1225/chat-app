# CLI contract

Installed in the backend image. Invoked from the host as `docker compose exec backend <command>`. The command talks only to the HTTP API at `API_URL` (default `http://localhost:8000`).

| Command | Behaviour | Exit code |
|---|---|---|
| `run-question <id> [--no-follow] [--request-id KEY] [--effort low\|high\|max]` | Generates one Idempotency-Key and prints it (`--request-id` passes an earlier one back, to recover that run), sends `POST /api/questions/{id}/runs`, and retries with the **same key** (backoff, up to 5 tries) on connection errors. Then follows the SSE trace, printing one line per event, resuming with `Last-Event-ID` after a drop. Ends by printing the answer headline, the table or selections, the rule check and the run ID | 0 succeeded · 2 rule failed · 3 needs clarification · 1 failed |
| `list-runs [--limit N] [--question ID]` | Table of runs: time, origin, status, headline or failure | 0 |
| `show-run <run-id>` | Full answer, rule check, failure and trace | 0 / 1 if not found |
| `list-questions` | Saved questions with IDs and last run status | 0 |
| `attach-dataset <name>` | **Admin, runs in the `db` container**: `docker compose exec -T db /admin/attach-dataset.sh <name> < any/path/dump.sql`. Reads plain SQL or custom format on standard input. Validates the name (`^[a-z][a-z0-9_]{0,40}$`), refuses an existing one, loads as the limited role `loader`, drops the new database again on failure, and grants `reader` SELECT on every schema (D50). `pagila` with no input loads the bundled example. The backend registers it the next time datasets are listed. | 0 / 1 |
| `add-batch` | **Admin, runs in the `db` container** (`docker compose exec db /admin/add-batch.sh`): applies `datasets/music/add_batch.sql` to `ds_music` (fails if already applied) | 0 / 1 |

Admin commands live in `db/admin/` and run inside the `db` container, which already has superuser access through its local socket. The backend never holds the superuser password. They are data-setup tools, not part of the run path.
