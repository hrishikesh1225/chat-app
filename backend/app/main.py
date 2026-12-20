"""The backend web server (FastAPI, run by uvicorn on port 8000).

On start (the "lifespan"):
  1. open the connection pool to the app database
  2. apply schema.sql (safe to repeat)
  3. create the Sarvam model client
  4. create the model-call gate (MAX_MODEL_CALLS slots) and the run executor
  5. settle runs the last stop cut off (Executor.recover)
On stop: cancel unfinished runs, then close the rest.

Routes so far:
  /api/runs, /api/questions/{id}/runs   runs (api/runs.py); their live trace (api/events.py)
  /api/questions, /api/datasets         saved questions; attached datasets
  GET /api/status   a health report (database, MCP server, model key, limits, gate, runs)
  GET /             the web client (static files from app/static)
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib import metadata, resources
from typing import Any

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from psycopg_pool import AsyncConnectionPool

from app.agent.demo import DemoModel
from app.agent.gate import ModelGate
from app.agent.model import Model, SarvamModel
from app.agent.tools import McpTools
from app.api.datasets import router as datasets_router
from app.api.events import router as events_router
from app.api.questions import router as questions_router
from app.api.runs import router as runs_router
from app.config import Settings, load_settings
from app.db import apply_schema, make_pool
from app.redact import Redactor
from app.runs.chat import MAX_QUESTIONS
from app.runs.executor import Executor, ToolsFactory

log = logging.getLogger("uvicorn.error")  # the log people already see

STATUS_CHECK_TIMEOUT = 3.0  # seconds; the status page must answer quickly even if a part is down


def _version() -> str:
    try:
        return metadata.version("boom-backend")
    except metadata.PackageNotFoundError:
        return "dev"


@dataclass
class AppContext:
    """Everything the routes need, created once at start-up."""

    settings: Settings
    pool: AsyncConnectionPool
    model: Model
    redact: Redactor
    gate: ModelGate
    executor: Executor
    open_tools: ToolsFactory


def create_app(settings: Settings | None = None, *, model: Model | None = None,
               open_tools: ToolsFactory | None = None) -> FastAPI:
    """Build the app. Tests pass their own settings, a FakeModel and fake tools (dependency injection)."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = make_pool(settings.app_dsn)
        await pool.open(wait=True, timeout=30)
        async with pool.connection() as conn:
            await apply_schema(conn)
        the_model = model or (DemoModel() if settings.demo_mode else SarvamModel(
            settings.sarvam_api_key, settings.model_id, base_url=settings.sarvam_base_url,
            max_tokens=settings.max_output_tokens, reasoning_effort=settings.reasoning_effort,
        ))
        redact = Redactor.from_settings(settings)
        gate = ModelGate(settings.max_model_calls)  # one gate for the whole backend: web and CLI runs share it
        tools_factory = open_tools or (lambda: McpTools.connect(
            settings.mcp_url, timeout=settings.query_timeout_seconds + 15))  # the query, plus a wait for a connection
        executor = Executor(pool, the_model, gate, redact, settings, tools_factory)
        app.state.ctx = AppContext(settings, pool, the_model, redact, gate, executor, tools_factory)
        recovered = await executor.recover()
        if any(recovered.values()):
            log.warning("runs cut off by the last stop: %(requeued)d queued again, %(interrupted)d marked as "
                        "interrupted", recovered)
        try:
            yield
        finally:
            await executor.stop()
            if model is None and hasattr(the_model, "aclose"):
                await the_model.aclose()
            await pool.close()

    app = FastAPI(title="Boom Box AI", version=_version(), lifespan=lifespan)
    for router in (runs_router, events_router, questions_router, datasets_router):
        app.include_router(router)

    @app.get("/api/status")
    async def status(request: Request) -> dict[str, Any]:
        ctx: AppContext = request.app.state.ctx
        database, mcp = await asyncio.gather(_check_database(ctx), _check_mcp(ctx))
        body = {
            "status": "ok" if database["ok"] and mcp["ok"] and (ctx.settings.has_api_key or ctx.settings.demo_mode) else "degraded",
            "version": _version(),
            "database": database,
            "mcp": mcp,
            "model": {
                "provider": "none" if ctx.settings.demo_mode else "sarvam",
                "id": "demo" if ctx.settings.demo_mode else ctx.settings.model_id,
                "demo": ctx.settings.demo_mode,
                "api_key_configured": ctx.settings.has_api_key,  # yes/no only, never the key
                "reasoning_effort": ctx.settings.reasoning_effort,
            },
            "limits": {
                "max_model_calls": ctx.settings.max_model_calls,
                "max_chat_questions": MAX_QUESTIONS,
                "max_steps_per_run": ctx.settings.max_steps,
            },
            "model_gate": ctx.gate.snapshot(),
            "runs": database.pop("runs", {}),
        }
        if not ctx.settings.has_api_key and not ctx.settings.demo_mode:
            body["hint"] = ("No API key is set. Put SARVAM_API_KEY in .env, or try the saved questions without one: "
                            "DEMO_MODE=on docker compose up --wait")
        return ctx.redact(body)

    # Last, so the API routes above take precedence over the static files.
    static_dir = resources.files("app").joinpath("static")
    app.mount("/", FreshFiles(directory=str(static_dir), html=True), name="client")
    return app


class FreshFiles(StaticFiles):
    """Ask the browser to check for a newer file each time, so an update shows on the next load."""

    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


async def _check_database(ctx: AppContext) -> dict[str, Any]:
    try:
        async with asyncio.timeout(STATUS_CHECK_TIMEOUT):
            async with ctx.pool.connection() as conn:
                cur = await conn.execute("SELECT count(*) AS n FROM saved_questions")
                n = (await cur.fetchone())["n"]
                cur = await conn.execute(
                    "SELECT status, count(*) AS n FROM runs WHERE status IN "
                    "('queued', 'running', 'waiting_for_model', 'needs_clarification') GROUP BY status")
                active = {r["status"]: r["n"] for r in await cur.fetchall()}
        runs = {s: active.get(s, 0) for s in ("queued", "running", "waiting_for_model", "needs_clarification")}
        return {"ok": True, "saved_questions": n, "runs": runs}
    except Exception as e:  # report, don't crash the status page
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}


async def _check_mcp(ctx: AppContext) -> dict[str, Any]:
    try:
        async with asyncio.timeout(STATUS_CHECK_TIMEOUT):
            async with streamable_http_client(ctx.settings.mcp_url) as (read, write, *_):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
        return {"ok": True, "url": ctx.settings.mcp_url, "tools": [t.name for t in tools.tools]}
    except BaseException as e:  # the MCP client reports failures as exception groups
        if isinstance(e, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        return {"ok": False, "url": ctx.settings.mcp_url, "error": _first_error(e)[:300]}


def _first_error(e: BaseException) -> str:
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


# served by app/serve.py
app = create_app()
