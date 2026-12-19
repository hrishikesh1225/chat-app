"""The live trace: events in order, and a reconnecting client gets only what it missed."""

import os
import uuid

import pytest

from app.cli import sse
from data import music_tools
from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")


async def test_stream_then_resume(fresh_schema):
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"}, note="Counting."),
                       answer_reply("3 tracks.")])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        r = await client.post("/api/runs", json={"question": "How many?", "dataset": "music"},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        run_id = r.json()["id"]
        r = await client.get(f"/api/runs/{run_id}/events")  # returns when the stream ends
        assert r.headers["content-type"].startswith("text/event-stream")
        events = list(sse(iter(r.text.split("\n"))))
        assert events[-1] == (None, "end", {"status": "succeeded"})
        assert [i for i, *_ in events[:-1]] == list(range(1, len(events)))
        types = [t for _, t, _ in events]
        assert types == ["status", "model_call_started", "model_call_finished", "model_note", "tool_call_started",
                         "tool_call_finished", "model_call_started", "model_call_finished", "status", "end"]
        assert events[4][2]["payload"]["arguments"]["sql"] == "SELECT count(*) FROM tracks"

        again = await client.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": "7"})
        assert [i for i, *_ in sse(iter(again.text.split("\n")))] == [8, 9, None]

        run = await wait_for_status(client, run_id)  # the stored trace is the same one
        assert [e["type"] for e in run["events"]] == types[:-1]


async def test_unknown_run_is_404(fresh_schema):
    async with running_app(FakeModel(), schema=fresh_schema) as (client, _):
        assert (await client.get(f"/api/runs/{uuid.uuid4()}/events")).status_code == 404
