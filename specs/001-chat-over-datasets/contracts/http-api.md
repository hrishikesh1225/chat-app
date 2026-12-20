# HTTP API contract (backend, port 8000)

All JSON. Run-creation endpoints **require** the `Idempotency-Key` header.
Errors are `{"error": "<code>", "message": "<one sentence>"}`, except FastAPI's own body-validation errors (422 `{"detail": [...]}`).

## Runs
### `POST /api/runs`
Body: `{ "question": str, "dataset": str, "rule": obj|null, "origin": "web"|"cli"|"api" }`
- **202** `{run}`: created, status `queued`
- **200** `{run}`: same key and same body seen before; returns the original run (its result too, once finished)
- **422**: same key with a different body (`{"error":"idempotency_key_reused"}`), or validation failure
- **422**: `{"error":"unknown_dataset"}` when the dataset isn't attached
- **409** for a follow-up (`follows: run id`): `chat_moved_on` if that run already has one (D72), `not_finished`, or `chat_full`
- **400**: missing, empty or over-200-character `Idempotency-Key` (`{"error":"missing_idempotency_key"}`)

### `POST /api/questions/{id}/runs`
Body: `{ "origin": "web"|"cli" }`. Same responses. Runs the saved question's current text, dataset and rule. **404** `question_not_found`. The request hash covers `{saved_question_id, origin}`, so a retry still matches if the question's text was edited in between.

### `GET /api/runs?limit=50&question_id=`
`{ runs: [run object] }`, newest first: each is the run object below (the answer's headline is `answer.headline`, a failure's text is `failure.message`), without the events.

### `GET /api/runs/{id}`
The full run: answer, rule_check, failure, and every event.

### `GET /api/runs/{id}/events` (SSE)
`text/event-stream`. Each message is `id: <seq>`, `event: <type>`, `data: <payload json>`.
- Honours the `Last-Event-ID` header and the `?after=` parameter, replaying later events from the database.
- Ends with `event: end` once the run is terminal or `needs_clarification`.

### `POST /api/runs/{id}/clarifications`
Body: `{ "field": "tracks.length", "meaning": "milliseconds" }`.
- Stores the answer for the dataset and resumes the run.
- **409** if the run isn't waiting for an answer about that field. Of several simultaneous answers, one gets 200.

## Saved questions
- `POST /api/questions` `{text, dataset, rule|null}` → **201** `{question}`
- `GET /api/questions` → `{questions: [...]}`, each with its latest run summary

## Datasets
- `GET /api/datasets` → `{datasets: [{name, title, attached_at}], warning}`; registers newly attached ones first
- `GET /api/datasets/{name}` → `{name, tables, unclear_fields, clarifications}`
- `POST /api/datasets/{name}/refresh` → the same, after reading the structure again
- `DELETE /api/datasets/{name}/clarifications?field=...` → forgets an answer, so it is asked again (D52); **404** if none is stored

## Status
Built in Phase 2 (health): `GET /api/status` → `{ status: "ok"|"degraded", version, database: {ok, saved_questions | error}, mcp: {ok, url, tools | error}, model: {provider, id, demo, api_key_configured}, limits: {max_model_calls, max_steps_per_run}, hint (only when there is no key and demo mode is off) }`. Each check has a 3 s timeout; the API key itself never appears, only whether one is set.

Added in Phase 3 (built): `model_gate: {limit, in_flight, waiting, peak}` and `runs: {queued, running, waiting_for_model, needs_clarification}` (counts of unfinished runs).

## Run object
`tokens` is `{}` until the first model call returns.
```json
{ "id": "uuid", "status": "running", "origin": "cli", "question": "...", "dataset": "music",
  "saved_question_id": 1, "created_at": "...", "started_at": "...", "finished_at": null,
  "rule": null, "answer": null, "rule_check": null, "failure": null, "clarification": null, "model_calls": 2,
  "tokens": {"prompt": 1840, "completion": 310, "cached": 512} }
```

## Thinking level (D60)

Both run-creating POSTs accept an optional `"effort": "low" | "high" | "max"`. Without it, the run uses `REASONING_EFFORT`. The run object returns the level it used as `effort` (null for runs from before this existed). It is part of the request, so the same key with another level is a **422**.

## Follow-up questions (D64)

`POST /api/runs` accepts an optional `"follows": "<run id>"`, the run this question continues. That run must exist (**404**), be on the same dataset (**422**) and be finished (**409**). A chat holds 7 questions, the most the model can see; after that the answer is **409** `chat_full`. It is part of the request, so a retry must send the same value. Run objects return `follows` (null if none) and `chat_id` (the first run of the chat). `GET /api/runs?chat_id=<id>` lists one chat.
