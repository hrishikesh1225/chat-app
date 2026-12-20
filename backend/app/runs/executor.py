"""Runs each accepted run in the background, one asyncio task per run.

Why a background task: the brief asks that 5 simultaneous requests are all *accepted*.
So POST /api/runs answers at once (202, status `queued`) and the work happens here, while
the client watches the run's status and trace. No client needs to stay connected.

What a run goes through (the state machine in data-model.md):

    queued --claim--> running <--> waiting_for_model --> succeeded | succeeded_rule_failed | failed
                         |
                         +--> needs_clarification --answer()--> queued --> ...

  claim         UPDATE ... SET status='running' WHERE status='queued'. Only one task can
                win this, so a run is never executed twice, whoever calls start().
  work          open the MCP tools, load the dataset's profile, run the agent loop
                (agent/loop.py), check the rule.
  model call    through the shared ModelGate. If no slot is free, the gate's on_wait
                callback sets `waiting_for_model` and logs it; on_acquire sets `running`.
                Once the slot is held, and just before the request leaves, `model_calls` goes
                up and `model_call_started` is logged, in one transaction. That is the billing
                boundary: model_calls = 0 means nothing can have been paid for.
  stop          stop() ends every run as soon as the service is told to stop (serve.py), so no
                model call starts after that. Runs that had called the model are failed there and
                then; the rest are left for recover().
  restart       recover() runs at start-up. No model call yet -> queued again. Otherwise ->
                failed (interrupted_by_restart); it is never re-run without the user asking.

Each status change and its trace event are written in one transaction, and a finished run
can't be changed, so history never contradicts the trace.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Callable

from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.agent.gate import ModelGate
from app.agent.loop import LoopResult, resume_messages, run_loop
from app.agent.model import Model, ModelError, ModelReply
from app.agent.prompts import build_system_prompt
from app.agent.retry import call_model
from app.agent.tools import ToolCallError, ToolsUnavailable
from app.config import Settings
from app.datasets.context import AskFirst, DatasetContext, load_context
from app.messages import failure
from app.redact import Redactor
from app.rules.trusted import trusted_mapping
from app.rules.verify import verify_playlist
from app.runs.chat import as_messages, earlier_turns
from app.runs.events import append_event

log = logging.getLogger(__name__)

TERMINAL = ("succeeded", "succeeded_rule_failed", "failed")
RULE_REPAIRS = 2  # times an answer that breaks the rule goes back to the model
STOP_SECONDS = 2.0  # for cancelled runs to unwind; after that they are settled anyway

ToolsFactory = Callable[[], AbstractAsyncContextManager[Any]]


class Executor:
    def __init__(self, pool: AsyncConnectionPool, model: Model, gate: ModelGate, redact: Redactor,
                 settings: Settings, open_tools: ToolsFactory):
        self.pool = pool
        self.model = model
        self.gate = gate
        self.redact = redact
        self.settings = settings
        self.open_tools = open_tools
        self._tasks: set[asyncio.Task] = set()
        self.stopping = False  # no run starts, calls the model or changes its status any more
        self.stopped = False   # every run is settled; live streams can close

    @property
    def active(self) -> int:
        return len(self._tasks)

    def start(self, run_id: Any) -> None:
        """Start the run in the background. Call only after the run's row is committed."""
        if self.stopping:
            return  # still `queued` in the database, so the next start picks it up
        task = asyncio.create_task(self._run(run_id), name=f"run-{run_id}")
        self._tasks.add(task)  # keep a reference, or asyncio may garbage-collect it mid-run
        task.add_done_callback(self._tasks.discard)

    async def stop(self) -> None:
        """End every run now. Safe to call twice: serve.py calls it on the stop signal, and the
        app's own shutdown calls it again. If this process is killed instead, recover() does it."""
        if self.stopping:
            return
        self.stopping = True
        try:
            tasks = list(self._tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=STOP_SECONDS)
            for run in await self._unfinished():
                if run["status"] != "queued" and run["model_calls"] > 0:
                    await self._interrupted(run)
        finally:
            self.stopped = True

    async def _unfinished(self) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(
                "SELECT id, status, model_calls FROM runs "
                "WHERE status IN ('queued', 'running', 'waiting_for_model') ORDER BY created_at")).fetchall()

    async def _interrupted(self, run: dict[str, Any]) -> None:
        await self._fail(run["id"], "interrupted_by_restart",
                         f"{run['model_calls']} model request(s) had been sent", settling=True)

    async def recover(self) -> dict[str, int]:
        """At start-up, before any request: settle the runs the last shutdown or crash cut off."""
        counts = {"requeued": 0, "interrupted": 0}
        for run in await self._unfinished():
            if run["status"] == "queued" or run["model_calls"] == 0:
                await self._transition(run["id"], "queued", payload={"reason": "the service restarted before this "
                                                                     "run called the model, so it starts again"})
                self.start(run["id"])
                counts["requeued"] += 1
            else:
                await self._interrupted(run)
                counts["interrupted"] += 1
        return counts

    async def answer(self, run_id: Any, field: str, meaning: str) -> bool:
        """Store the user's clarification and continue the run. False if the run isn't waiting
        for this field: the conditional UPDATE lets only one of two simultaneous answers win."""
        meaning = self.redact(meaning)
        async with self.pool.connection() as conn, conn.transaction():
            run = await (await conn.execute(
                "UPDATE runs SET status = 'queued' WHERE id = %s AND status = 'needs_clarification' "
                "AND clarification->>'field' = %s RETURNING id, dataset, messages, clarification",
                (run_id, field))).fetchone()
            if run is None:
                return False
            await conn.execute(
                "INSERT INTO clarifications (dataset, field, meaning) VALUES (%s, %s, %s) "
                "ON CONFLICT (dataset, field) DO UPDATE SET meaning = EXCLUDED.meaning, answered_at = now()",
                (run["dataset"], field, meaning))
            messages = resume_messages(run["messages"], run["clarification"]["tool_call_id"], meaning)
            await conn.execute("UPDATE runs SET messages = %s WHERE id = %s", (Jsonb(messages), run_id))
            await append_event(conn, run_id, "clarification_answered", {"field": field, "meaning": meaning},
                               redact=self.redact)
        self.start(run_id)
        return True

    # ------------------------------------------------------------------ one run

    async def _run(self, run_id: Any) -> None:
        try:
            run = await self._claim(run_id)
            if run is None:
                return  # already claimed by another task, or not queued any more
            if not getattr(self.model, "configured", True):
                await self._fail(run_id, "missing_api_key", None)
                return
            try:
                async with self.open_tools() as tools:
                    result = await self._work(run, tools)
            except ToolsUnavailable as e:
                await self._fail(run_id, "tools_unavailable", str(e))
                return
            await self._finish(run_id, result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a bug, not a model failure: record it, never leave the run hanging
            log.exception("run %s crashed", run_id)
            await self._fail(run_id, "internal_error", f"{type(e).__name__}: {e}")

    async def _work(self, run: dict[str, Any], tools: Any) -> LoopResult:
        run_id, rule = run["id"], run["rule"]
        try:
            context = await load_context(self.pool, tools, run["dataset"])
        except ToolCallError as e:
            raise ToolsUnavailable(f"the dataset's structure could not be read: {e}") from None

        model = self.model
        if run["effort"] and hasattr(model, "with_effort"):
            model = model.with_effort(run["effort"])

        async def call(messages: list, schemas: list, step: int) -> ModelReply:
            return await self._call_model(model, run_id, messages, schemas, step=step)

        async def emit(type_: str, payload: dict[str, Any]) -> None:
            await self._event(run_id, type_, payload)

        paused = run["clarification"] or {}
        system_prompt = build_system_prompt(context, rule)
        history = run["messages"] or None  # set if the run paused for a clarification
        if run["follows"] and not history:
            async with self.pool.connection() as conn:
                turns = await earlier_turns(conn, run["follows"])
            history = [{"role": "system", "content": system_prompt}, *as_messages(turns),
                       {"role": "user", "content": run["question"]}]
        return await run_loop(
            question=run["question"], system_prompt=system_prompt, dataset=run["dataset"],
            rule=rule, call_model=call, tools=AskFirst(tools, context), tool_schemas=tools.schemas, emit=emit,
            check_rule=_rule_checker(context, tools), max_steps=self.settings.max_steps,
            resend_reasoning=self.settings.resend_reasoning,
            max_tool_calls_per_reply=self.settings.max_tool_calls_per_reply, rule_repairs=RULE_REPAIRS,
            clarify=context.clarification, unit_unknown=context.unit_unknown,
            history=history, steps_done=paused.get("step", 0))

    async def _finish(self, run_id: Any, result: LoopResult) -> None:
        messages = Jsonb(self.redact(result.messages))
        if result.status == "failed":
            await self._fail(run_id, *result.failure, messages=messages)
        elif result.status == "needs_clarification":
            await self._transition(run_id, "needs_clarification", messages=messages,
                                   clarification=Jsonb(self.redact({**result.clarification, "step": result.steps})))
        else:
            await self._transition(
                run_id, result.status, messages=messages, finished_at=_NOW, answer=Jsonb(self.redact(result.answer)),
                rule_check=Jsonb(self.redact(result.rule_check)) if result.rule_check else None)

    async def _call_model(self, model: Model, run_id: Any, messages: list, tools: list, *, step: int) -> ModelReply:
        waiting_event = {"limit": self.gate.limit}

        async def on_wait():
            await self._transition(run_id, "waiting_for_model", event="waiting_for_model", payload=waiting_event)

        async def on_acquire():
            await self._transition(run_id, "running")

        @asynccontextmanager
        async def slot():
            async with self.gate.slot(on_wait=on_wait, on_acquire=on_acquire):
                if self.stopping:
                    raise asyncio.CancelledError
                await self._record_sending(run_id, step)
                yield

        async def on_retry(attempt: int, wait: float, err: ModelError):
            await self._event(run_id, "model_retry",
                              {"attempt": attempt, "wait_seconds": round(wait, 2), "error": err.type, "detail": err.detail})

        reply, attempts = await call_model(model, messages, tools, slot=slot, on_retry=on_retry)
        await self._record_reply(run_id, reply, step, attempts)
        return reply

    # ------------------------------------------------------------------ database helpers

    async def _claim(self, run_id: Any) -> dict[str, Any] | None:
        async with self.pool.connection() as conn, conn.transaction():
            run = await (await conn.execute(
                "UPDATE runs SET status = 'running', started_at = COALESCE(started_at, now()), model = %s "
                "WHERE id = %s AND status = 'queued' RETURNING *", (getattr(self.model, "model_id", None), run_id))).fetchone()
            if run:
                await append_event(conn, run_id, "status", {"status": "running"}, redact=self.redact)
            return run

    async def _transition(self, run_id: Any, status: str, *, event: str = "status",
                          payload: dict[str, Any] | None = None, settling: bool = False, **fields: Any) -> bool:
        """Change the status and log it, together. Does nothing to a run that has finished, or
        while stopping: a run cut off by the stop must not record that as its own failure."""
        if self.stopping and not settling:
            return False
        fields = {"status": status, **fields}
        sets = [sql.SQL("{} = {}").format(sql.Identifier(k), sql.SQL("now()") if v is _NOW else sql.Placeholder(k))
                for k, v in fields.items()]
        params = {k: v for k, v in fields.items() if v is not _NOW} | {"_id": run_id, "_done": list(TERMINAL)}
        query = sql.SQL("UPDATE runs SET {} WHERE id = %(_id)s AND status <> ALL(%(_done)s)").format(
            sql.SQL(", ").join(sets))
        async with self.pool.connection() as conn, conn.transaction():
            changed = (await conn.execute(query, params)).rowcount == 1
            if changed:
                await append_event(conn, run_id, event, {"status": status, **(payload or {})}, redact=self.redact)
        return changed

    async def _event(self, run_id: Any, type_: str, payload: dict[str, Any]) -> None:
        async with self.pool.connection() as conn:
            await append_event(conn, run_id, type_, payload, redact=self.redact)

    async def _record_sending(self, run_id: Any, step: int) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE runs SET model_calls = model_calls + 1 WHERE id = %s", (run_id,))
            await append_event(conn, run_id, "model_call_started", {"step": step}, redact=self.redact)

    async def _record_reply(self, run_id: Any, reply: ModelReply, step: int, attempts: int) -> None:
        u = reply.usage
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                """UPDATE runs SET tokens = jsonb_build_object(
                           'prompt',     COALESCE((tokens->>'prompt')::int, 0) + %(p)s,
                           'completion', COALESCE((tokens->>'completion')::int, 0) + %(c)s,
                           'cached',     COALESCE((tokens->>'cached')::int, 0) + %(k)s)
                   WHERE id = %(id)s""",
                {"p": u.prompt_tokens, "c": u.completion_tokens, "k": u.cached_tokens, "id": run_id})
            await append_event(conn, run_id, "model_call_finished", {
                "step": step, "attempts": attempts, "finish_reason": reply.finish_reason,
                "prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens}, redact=self.redact)

    async def _fail(self, run_id: Any, type_: str, detail: str | None, **fields: Any) -> None:
        record = self.redact(failure(type_, detail))
        await self._transition(run_id, "failed", event="error", payload=record, failure=Jsonb(record),
                               finished_at=_NOW, **fields)


class _Now:
    """Marker: set this column to the database's now()."""


_NOW = _Now()


def _rule_checker(context: DatasetContext, raw_tools: Any):
    """verify_playlist, with the unit and date column the user confirmed (rules/trusted.py)."""
    async def check(*, rule, field_mapping, selections, dataset, tools) -> dict[str, Any]:
        # `tools` is the model's ask-first wrapper; our own queries use the plain tools.
        mapping, sources, problems = trusted_mapping(field_mapping, context)
        if problems:
            return {"passed": False, "violations": problems, "data": {"sources": sources}}
        checked = await verify_playlist(rule=rule, field_mapping=mapping, selections=selections,
                                        dataset=dataset, tools=raw_tools)
        checked["data"] = {**checked["data"], "duration_unit": mapping.get("duration_unit"), "sources": sources,
                           "artist_field": f"{mapping.get('tracks_table')}.{mapping.get('artist')}"}
        return checked

    return check
