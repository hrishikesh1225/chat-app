# Boom Box AI: chat over datasets

Ask questions about a PostgreSQL dataset in plain language, save them, and run them again as the data changes. Every run is kept with its answer and the steps that led to it.

The box at the bottom continues the open chat, so you can ask follow-ups like "what about jazz?". A chat holds up to seven questions, because the model sees all of them each time. **New chat** starts over. Any answered question can be saved and run again. When you save a follow-up, the app offers it written out in full, so it makes sense without the chat.

The bundled dataset is a made-up listening history of 7,810 records. The demo user is Asha, who wants a 28 to 30 minute commute playlist from songs played in the last 30 days, with no artist twice. The app checks that rule against the database itself.

## Start

You need Docker with Compose v2, a Sarvam API key, and port 8000 free (or [choose another](#if-something-goes-wrong)).

From the folder this README is in:

```bash
cp .env.example .env      # then put your key in SARVAM_API_KEY
docker compose up --build --wait
```

Open http://localhost:8000. The dataset loads on the first start only.

### Without an API key

```bash
DEMO_MODE=on docker compose up --build --wait
```

This answers the two saved questions with scripted replies instead of a model. The queries, the data, the questions about unclear fields and the rule check are all real. The page says it is in demo mode, and so does each run in history. To any other question it says it can't answer. Run the normal start command to leave demo mode.

## Run a saved question from the command line

Two questions are already saved: 1 is the playlist, 2 is Asha's most-played artists of the last two days. The page doesn't need to be open.

```bash
docker compose exec backend run-question 1
```

The first run on a dataset may stop to ask what a field means, such as the unit of `tracks.length`. Answer it on the page. For the bundled data, choose `played_at` and `milliseconds`. The answer is remembered, so later runs don't ask. To correct one, open **Fields** on the page and choose **Ask me again**.

| Command (after `docker compose exec backend`) | What it does |
|---|---|
| `list-questions` | Saved questions and their ids |
| `run-question <id>` | Runs one and follows it. `--request-id KEY` picks up an earlier request instead of starting a new run. `--effort low`, `high` or `max` sets how hard the model thinks |
| `list-runs` | History, newest first |
| `show-run <run-id>` | One run: steps, answer, rule check |

`run-question` exits with 0 if it succeeded, 1 if it failed, 2 if the answer breaks the rule, and 3 if it needs a clarification.

## See an answer change

```bash
docker compose exec backend run-question 2
docker compose exec db /admin/add-batch.sh
docker compose exec backend run-question 2
```

This adds 40 recent plays, 15 of them by a new artist, Wild Tides. Before, two artists share first place with 6 plays. After, Wild Tides leads with 15. Open the new run on the page, then **Compared with…**, to see what changed since the last one. Question 1 should change too, because it starts with the artists played most in the last two days.

## Attach your own dataset

Any PostgreSQL dump works, from any folder: plain SQL, or `pg_dump`'s custom format.

```bash
docker compose exec -T db /admin/attach-dataset.sh mydata < /path/to/dump.sql
```

Reload the page and pick it. Tables, fields and types are discovered automatically. There is no upload button, because the app itself can only read datasets. To try the bundled second dataset, a DVD rental shop:

```bash
docker compose exec db /admin/attach-dataset.sh pagila
```

## Test

No API key or credits needed.

```bash
docker compose run --rm backend pytest
docker compose run --rm mcp pytest
docker compose run --rm page-tests
docker compose exec -T db /admin/test-scripts.sh
bash scripts/test-own-dataset.sh
```

These cover the backend, the dataset tools, the page's logic, the attach and batch commands, and a dataset with unfamiliar names taken from attaching to the rule check. The last two need the app running. They use throwaway datasets and remove them. The first command shows five tests as skipped: the last one runs those.

The tests the brief asks for, in `backend/tests/`:

| Behaviour | File |
|---|---|
| Dataset rule | `test_rule.py`, `test_verify.py` |
| Duplicate requests | `test_idempotency.py` |
| Two-call limit with five requests | `test_concurrency.py` |

## Settings

Set these in `.env`, then run the start command again.

| Setting | Default | Meaning |
|---|---|---|
| `MAX_MODEL_CALLS` | 2 | Model calls in flight at once, page and command line together |
| `MAX_STEPS` | 16 | Model calls allowed in one run |
| `QUERY_TIMEOUT_SECONDS` | 5 | When a query on a dataset is cancelled. Raise it, to 30 for example, for tables with tens of millions of rows |
| `DB_POOL_SIZE` | 8 | Connections per dataset, shared by all runs |
| `APP_PORT` | 8000 | The port the app opens on |
| `MODEL_ID` | `deepseekv4.1-flash-1214` | The DeepSeek V4.1 Flash version |
| `DEMO_MODE` | `off` | Scripted replies instead of a model, to try the app without a key |
| `REASONING_EFFORT` | `low` | How hard the model thinks when a question doesn't say: `low`, `high`, `max` or `none`. `none` can't finish the playlist |

## If something goes wrong

- **The page says no API key is set:** add it to `.env` and run the start command again.
- **"Port is already allocated":** something else uses port 8000. Put `APP_PORT=8080` in `.env`, run the start command again, and open http://localhost:8080.
- **A part isn't running:** `docker compose ps`, then `docker compose logs backend`.
- **Start over:** `docker compose down -v` deletes all history and attached datasets.

## More

- [Design decisions](docs/design-decisions.md), one page
- [Requirements](docs/requirements-traceability.md), each line of the brief with its proof and status
- [Decision log](docs/decision-log.md), every choice with its alternatives
- [Specification and plan](specs/001-chat-over-datasets/)
