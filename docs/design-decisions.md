# Design decisions

**What the page and the command share.** Everything except the display. Both are thin clients of one FastAPI backend, which owns the queue, the agent loop, the model limit and the history. A run is a background task there, so it finishes with every client closed. Dataset access goes through a separate MCP server that logs in to Postgres as a read-only role.

**Where the limit is enforced.** In one place in the backend: a semaphore around each model request, not each run. A run holds a slot only while a request is out, not while it queries data, waits to retry or waits for the user. Extra runs are accepted at once and shown as waiting. The limit is per process, so the backend runs as a single worker.

**How a retried request is recognised.** The client makes one key per click or command and sends it with every retry. The key has a unique constraint in Postgres, so the database decides between simultaneous copies: one creates the run, the rest get that run back. The same key with a different request is refused. Running a saved question again uses a new key, so it creates a new history entry.

**If the service restarts during a model call.** The user sees the run marked failed: it was interrupted, calls up to that point may have been billed, and it was not retried. On a planned stop, runs end as soon as the signal arrives, so no further call starts. Just before each request leaves, the backend records that it is being sent. After a restart:

- A run that had sent nothing is queued again, because nothing can have been paid for.
- A run that had sent something is never re-run automatically.

So a second paid call happens only if the user runs the question again. The same applies to timeouts and lost connections, where the first call may have been billed. Rate limits, server errors and failed connections are retried automatically, with growing waits.

**How the rule is checked.** The model supplies the ids it picked and the names of the columns it used. The backend then runs its own queries and recomputes the total, the dates and the repeats. If a field was unclear, its meaning comes from the user's answer, never the model's guess. An answer that breaks the rule goes back to the model at most twice, then is shown as failing.

**One trade-off.** Runs live in the backend process, not in a job queue such as Celery. There is less to start and one obvious place for the limit, but a restart loses the work of a run in progress, and a second backend would need a shared limit. For one instance and two calls at a time, I chose the simpler system.

**Follow-up questions.** Each is its own run, with its own trace, that names the run it follows. The model sees the earlier questions, answers and queries, but only to understand what is meant: every figure is queried again, so a chat never repeats stale numbers. To save one, the model also writes the question out in full, and the user checks it first.

**Nothing invented.** Code, not the prompt, checks that every column in a query exists where it is read, and that every column and figure in an answer matches a query result. An answer that can't be matched is withheld. It can't judge whether words describe a figure correctly, so each table shows where its columns come from.
