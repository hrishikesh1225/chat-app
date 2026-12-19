"""Run the whole backend in-process, for tests that drive the real HTTP routes.

Why not FastAPI's TestClient (used in test_status.py)? TestClient runs the app in a second
thread with its own event loop. FakeModel's "hold the call open" switches are asyncio
events, which only work inside one loop. So here:
  - the app's start-up and shut-down (its lifespan) run in the test's own loop;
  - httpx sends requests straight into the app (ASGITransport): no network, no port;
  - the app's database pool points at a throwaway schema, through the connection
    string's search_path option, so tests never write to real run history.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx
from psycopg.conninfo import make_conninfo

from app.config import load_settings
from app.main import create_app
from fakes import FakeTools

TERMINAL = {"succeeded", "succeeded_rule_failed", "failed"}


@asynccontextmanager
async def running_app(model, *, schema: str, max_model_calls: int = 2, tools=None, **overrides):
    """Start the app with `model` and a model-call limit. Yields (client, app).

    `tools` stands in for the MCP server: by default a dataset with no tables. Pass
    tools="mcp" to use the real one."""
    settings = replace(
        load_settings(),
        app_dsn=make_conninfo(os.environ["APP_DSN"], options=f"-c search_path={schema}"),
        max_model_calls=max_model_calls,
        **overrides,
    )
    fake = tools or FakeTools({"list_tables": [], "list_datasets": [{"name": "music", "database": "ds_music"}]})

    @asynccontextmanager
    async def open_fake():
        yield fake

    app = create_app(settings, model=model, open_tools=None if tools == "mcp" else open_fake)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app


async def wait_for_status(client, run_id: str, statuses=TERMINAL, timeout: float = 5.0) -> dict:
    """Poll GET /api/runs/{id} until the run reaches one of `statuses`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run.get("status") in statuses:
            return run
        if loop.time() > deadline:
            raise AssertionError(f"run {run_id} stuck in {run.get('status')!r}")
        await asyncio.sleep(0.01)
