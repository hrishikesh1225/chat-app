"""HTTP routes for runs (contracts/http-api.md).

  POST /api/runs                  ask a question             202 new | 200 repeat | 422 | 400
  POST /api/questions/{id}/runs   run a saved question       same responses
  GET  /api/runs                  history, newest first
  GET  /api/runs/{id}             one run, with its whole trace
  POST /api/runs/{id}/clarifications   answer a paused run's question; it then continues

Both run-creating POSTs require an Idempotency-Key header (see runs/service.py for why). They answer
straight away; the run itself happens in the background (runs/executor.py). The run is
started only after its row is committed, so the background task is sure to find it.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.agent.tools import ToolCallError, ToolsUnavailable
from app.datasets.context import sync_datasets
from app.rules.spec import check_rule_spec
from app.runs.chat import MAX_QUESTIONS, questions_so_far
from app.runs.service import ChatMovedOn, IdempotencyKeyReused, InvalidIdempotencyKey, create_run

router = APIRouter(prefix="/api")

# What a client sees of a run. Internal columns (the key, the hash, the model
# conversation) stay out.
RUN_FIELDS = ["id", "status", "origin", "question", "dataset", "saved_question_id", "rule", "created_at",
              "started_at", "finished_at", "answer", "rule_check", "failure", "clarification", "model_calls", "tokens", "effort", "model",
              "follows"]

# `none` is left out: with no thinking at all, the model can't finish harder questions (D57).
Effort = Literal["low", "high", "max"]


FINISHED = ("succeeded", "succeeded_rule_failed", "failed")


class RunRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    dataset: str = Field(min_length=1, max_length=100)
    rule: dict[str, Any] | None = None
    origin: Literal["web", "cli", "api"] = "api"
    effort: Effort | None = None  # None: the server's default
    follows: uuid.UUID | None = None  # the run this question follows up on

    _rule = field_validator("rule")(check_rule_spec)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("the question is empty")
        return question


class ClarificationRequest(BaseModel):
    field: str = Field(min_length=1, max_length=300)
    meaning: str = Field(min_length=1, max_length=200)


class SavedRunRequest(BaseModel):
    origin: Literal["web", "cli"] = "web"
    effort: Effort | None = None


def _error(status: int, error: str, message: str) -> JSONResponse:
    return JSONResponse({"error": error, "message": message}, status_code=status)


def _public(run: dict[str, Any]) -> dict[str, Any]:
    return {**{k: run.get(k) for k in RUN_FIELDS}, "chat_id": run.get("chat_id") or run["id"]}


async def _create(request: Request, key: str | None, client_body: dict[str, Any], **fields: Any) -> JSONResponse:
    ctx = request.app.state.ctx
    effort = client_body.get("effort") or ctx.settings.reasoning_effort
    client_body = {k: v for k, v in client_body.items() if k not in ("effort", "follows") or v is not None}
    try:
        async with ctx.pool.connection() as conn:
            result = await create_run(conn, idempotency_key=key, request=client_body, effort=effort, **fields)
    except InvalidIdempotencyKey as e:
        return _error(400, "missing_idempotency_key", str(e))
    except IdempotencyKeyReused as e:
        return _error(422, "idempotency_key_reused", str(e))
    except ChatMovedOn:
        return _error(409, "chat_moved_on", "This chat already has a newer question, perhaps from another tab. It is shown "
                                            "now. Yours wasn't asked: read the new answer, then ask again if you still want to.")
    # The connection block above has ended, so the new row is committed. Now start it.
    if result.created:
        ctx.executor.start(result.run["id"])
    return JSONResponse(jsonable_encoder(_public(result.run)), status_code=202 if result.created else 200)


async def _dataset_known(ctx: Any, name: str) -> bool:
    async with ctx.pool.connection() as conn:
        if await (await conn.execute("SELECT 1 FROM datasets WHERE name = %s", (name,))).fetchone():
            return True
    try:  # perhaps it was attached a moment ago
        async with ctx.open_tools() as tools:
            return name in await sync_datasets(ctx.pool, tools)
    except (ToolsUnavailable, ToolCallError):
        return False


@router.post("/runs")
async def post_run(body: RunRequest, request: Request,
                   idempotency_key: str | None = Header(default=None)) -> JSONResponse:
    if not await _dataset_known(request.app.state.ctx, body.dataset):
        return _error(422, "unknown_dataset", f"No dataset called {body.dataset!r}. GET /api/datasets lists them.")
    chat_id = None
    if body.follows:
        async with request.app.state.ctx.pool.connection() as conn:
            before = await (await conn.execute("SELECT id, chat_id, status, dataset FROM runs WHERE id = %s",
                                               (body.follows,))).fetchone()
            asked = await questions_so_far(conn, body.follows)
        if not before:
            return _error(404, "run_not_found", f"No run with id {body.follows} to follow up on.")
        if before["dataset"] != body.dataset:
            return _error(422, "other_dataset", f"This chat is about {before['dataset']!r}. Start a new chat for another dataset.")
        if before["status"] not in FINISHED:
            return _error(409, "not_finished", "The last question in this chat isn't finished yet.")
        if asked >= MAX_QUESTIONS:
            return _error(409, "chat_full", f"This chat has reached its limit of {MAX_QUESTIONS} questions. Start a new chat.")
        chat_id = before["chat_id"] or before["id"]
    return await _create(request, idempotency_key, body.model_dump(mode="json"), question=body.question,
                         dataset=body.dataset, rule=body.rule, origin=body.origin, follows=body.follows, chat_id=chat_id)


@router.post("/questions/{question_id}/runs")
async def post_saved_question_run(question_id: int, request: Request, body: SavedRunRequest | None = None,
                                  idempotency_key: str | None = Header(default=None)) -> JSONResponse:
    body = body or SavedRunRequest()
    async with request.app.state.ctx.pool.connection() as conn:
        cur = await conn.execute("SELECT id, text, dataset, rule FROM saved_questions WHERE id = %s", (question_id,))
        saved = await cur.fetchone()
    if not saved:
        return _error(404, "question_not_found", f"No saved question with id {question_id}.")
    # The hash covers what the client sent, so a retry still matches if the text was edited meanwhile.
    client_body = {"saved_question_id": question_id, **body.model_dump()}
    return await _create(request, idempotency_key, client_body, question=saved["text"], dataset=saved["dataset"],
                         rule=saved["rule"], origin=body.origin, saved_question_id=question_id)


@router.get("/runs")
async def list_runs(request: Request, limit: int = Query(50, ge=1, le=500),
                    question_id: int | None = None, chat_id: uuid.UUID | None = None) -> dict[str, Any]:
    async with request.app.state.ctx.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM runs WHERE (%(q)s::int IS NULL OR saved_question_id = %(q)s) "
            "AND (%(chat)s::uuid IS NULL OR coalesce(chat_id, id) = %(chat)s) "
            "ORDER BY created_at DESC, id LIMIT %(limit)s", {"q": question_id, "chat": chat_id, "limit": limit})
        runs = await cur.fetchall()
    return jsonable_encoder({"runs": [_public(r) for r in runs]})


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, request: Request) -> JSONResponse:
    async with request.app.state.ctx.pool.connection() as conn:
        run = await (await conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,))).fetchone()
        if not run:
            return _error(404, "run_not_found", f"No run with id {run_id}.")
        cur = await conn.execute(
            "SELECT seq, type, payload, created_at FROM run_events WHERE run_id = %s ORDER BY seq", (run_id,))
        events = await cur.fetchall()
    return JSONResponse(jsonable_encoder({**_public(run), "events": events}))


@router.post("/runs/{run_id}/clarifications")
async def answer_clarification(run_id: uuid.UUID, body: ClarificationRequest, request: Request) -> JSONResponse:
    if not body.meaning.strip():
        return _error(422, "empty_answer", "The answer is empty.")
    if not await request.app.state.ctx.executor.answer(run_id, body.field, body.meaning.strip()):
        return _error(409, "not_waiting", "This run isn't waiting for an answer about that field. "
                                          "It may already have been answered.")
    return await get_run(run_id, request)
