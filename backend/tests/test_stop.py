"""A planned stop, such as `docker compose restart`, while a run is calling the model: no
model call may start after the stop signal. Uses the real server class in its own process."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

# A model that never finishes: it logs the time of each call and asks for another query.
# Calls are short, so a server that kept working after the signal would be caught.
SERVER = """
import asyncio, os, sys, time
from contextlib import asynccontextmanager
from dataclasses import replace
from psycopg.conninfo import make_conninfo
from app.config import load_settings
from app.main import create_app
from app.serve import Server
from fakes import FakeTools, tool_reply

schema, port, log = sys.argv[1:]

class Endless:
    async def complete(self, messages, tools):
        with open(log, "a") as f:
            f.write(f"{time.time()}\\n")
        await asyncio.sleep(0.05)
        return tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"})

@asynccontextmanager
async def tools():
    yield FakeTools({"list_tables": [], "run_query": {"columns": ["n"], "rows": [[1]], "sources": [[]]}})

settings = replace(load_settings(), max_steps=100000,
                   app_dsn=make_conninfo(os.environ["APP_DSN"], options=f"-c search_path={schema}"))
Server(create_app(settings, model=Endless(), open_tools=tools), host="127.0.0.1", port=int(port)).run()
"""


async def test_no_model_call_starts_after_the_stop_signal(fresh_schema, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = tmp_path / "calls.log"
    log.touch()
    here = Path(__file__).parent
    server = subprocess.Popen([sys.executable, "-c", SERVER, fresh_schema, str(port), str(log)],
                              env={**os.environ, "PYTHONPATH": f"{here.parent}:{here}"},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            for _ in range(200):
                try:
                    await client.get("/api/questions")
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.05)
            run_id = (await client.post("/api/runs", json={"question": "Loop?", "dataset": "music"},
                                        headers={"Idempotency-Key": str(uuid.uuid4())})).json()["id"]
            async with client.stream("GET", f"/api/runs/{run_id}/events") as stream:  # like an open page
                lines = stream.aiter_lines()
                while len(log.read_text().split()) < 3:
                    await anext(lines)
                signalled = time.time()
                server.send_signal(signal.SIGTERM)
                received = [line async for line in lines]
            await asyncio.to_thread(server.wait, 10)
            took = time.time() - signalled
    finally:
        if server.poll() is None:
            server.kill()

    calls = [float(t) for t in log.read_text().split()]
    assert [t for t in calls if t > signalled + 0.15] == []  # uvicorn notices the signal within 0.1 s
    assert took < 2.5  # not the 3 s wait for connections to close
    # The open page is told why its run ended.
    events = [json.loads(line[6:]) for line in received if line.startswith("data: ")]
    assert any(e.get("payload", {}).get("type") == "interrupted_by_restart" for e in events)
    assert "event: end" in received


async def test_stopping_settles_runs_and_starts_no_others(fresh_schema):
    model = FakeModel(default=answer_reply(), hold=True)

    async def submit(client, question):
        r = await client.post("/api/runs", json={"question": question, "dataset": "music"},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        assert r.status_code == 202
        return r.json()["id"]

    async with running_app(model, schema=fresh_schema, max_model_calls=1) as (client, app):
        calling = await submit(client, "Calling?")
        await model.wait_until(lambda: model.held == 1)
        waiting = await submit(client, "Waiting?")
        await model.wait_until(lambda: app.state.ctx.gate.waiting == 1)

        await app.state.ctx.executor.stop()
        run = (await client.get(f"/api/runs/{calling}")).json()
        assert run["status"] == "failed" and run["failure"]["type"] == "interrupted_by_restart"
        late = await submit(client, "Late?")  # accepted, and kept for the next start
        assert (await client.get(f"/api/runs/{late}")).json()["status"] == "queued"
        assert model.started == 1

        # A run that hadn't called the model isn't failed. Its stream closes without `end`,
        # so the client reconnects and follows it after the restart.
        body = (await asyncio.wait_for(client.get(f"/api/runs/{waiting}/events"), 3)).text
        assert "event: end" not in body and "event: error" not in body

    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        for run_id in (waiting, late):
            assert (await wait_for_status(client, run_id))["status"] == "succeeded"
