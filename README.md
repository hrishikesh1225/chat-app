# Boom Box AI: chat over datasets

Ask questions about a PostgreSQL dataset in plain language, save them, and run them again as the data changes. Every run is kept with its answer and the steps that led to it.

The bundled dataset is a made-up listening history of 7,810 records. The demo user is Asha, who wants a 28 to 30 minute commute playlist from songs played in the last 30 days, with no artist twice. The app checks that rule against the database itself.

## Start

You need Docker with Compose v2, a Sarvam API key, and port 8000 free.

From the folder this README is in:

```bash
cp .env.example .env      # then put your key in SARVAM_API_KEY
docker compose up --build --wait
```

Open http://localhost:8000. The dataset loads on the first start only.

## Run a saved question from the command line

Question 1, the playlist, is already saved. The page doesn't need to be open.

```bash
docker compose exec backend run-question 1
```

The first run on a dataset may stop to ask what a field means, such as the unit of `tracks.length`. Answer it on the page. For the bundled data, choose `played_at` and `milliseconds`. The answer is remembered, so later runs don't ask. To correct one, open **Tables and fields** on the page and choose **Ask me again**.

| Command (after `docker compose exec backend`) | What it does |
|---|---|
| `list-questions` | Saved questions and their ids |
| `run-question <id>` | Runs one and follows it. `--request-id KEY` picks up an earlier request instead of starting a new run |
| `list-runs` | History, newest first |
| `show-run <run-id>` | One run: steps, answer, rule check |

`run-question` exits with 0 if it succeeded, 1 if it failed, 2 if the answer breaks the rule, and 3 if it needs a clarification.

## See an answer change

```bash
docker compose exec db /admin/add-batch.sh
docker compose exec backend run-question 1
```

This adds 40 recent plays, 15 of them by a new artist, Wild Tides. The question asks to start with the artists played most in the last two days, so Wild Tides should now appear. Open the new run on the page to see what changed since the last one.

## Attach your own dataset

Any PostgreSQL dump works, from any folder: plain SQL, or `pg_dump`'s custom format.

```bash
docker compose exec -T db /admin/attach-dataset.sh mydata < /path/to/dump.sql
```

Reload the page and pick it. Tables, fields and types are discovered automatically. To try the bundled second dataset, a DVD rental shop:

```bash
docker compose exec db /admin/attach-dataset.sh pagila
```

## Test

No API key or credits needed.

```bash
docker compose run --rm backend pytest
docker compose run --rm mcp pytest
```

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
| `MODEL_ID` | `deepseekv4.1-flash-1017` | The Sarvam model. `deepseekv4.1-flash-1214` is the newer version |
| `REASONING_EFFORT` | empty | How hard the model thinks: `low`, `high`, `max` or `none`. Empty uses Sarvam's default, `high` |

## If something goes wrong

- **The page says no API key is set:** add it to `.env` and run the start command again.
- **A part isn't running:** `docker compose ps`, then `docker compose logs backend`.
- **Start over:** `docker compose down -v` deletes all history and attached datasets.

## More

- [Design decisions](docs/design-decisions.md), one page
- [Decision log](docs/decision-log.md), every choice with its alternatives
- [Specification and plan](specs/001-chat-over-datasets/)
