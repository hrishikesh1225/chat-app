"""Restarts: what the user sees, and whether a second paid call could happen (it can't,
unless they ask for one)."""

import os
import uuid

import pytest

from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")


async def submit(client, n):
    r = await client.post("/api/runs", json={"question": f"Question {n}?", "dataset": "music"},
                          headers={"Idempotency-Key": str(uuid.uuid4())})
    return r.json()["id"]


async def test_restart_with_one_run_mid_call_and_one_still_waiting(fresh_schema):
    before = FakeModel(default=answer_reply(), hold=True)
    async with running_app(before, schema=fresh_schema, max_model_calls=1) as (client, app):
        calling = await submit(client, 1)
        await before.wait_until(lambda: before.held == 1)
        waiting = await submit(client, 2)
        await before.wait_until(lambda: app.state.ctx.gate.waiting == 1)
        # leaving the block stops the app with a call in flight

    after = FakeModel(default=answer_reply("Fresh answer."))
    async with running_app(after, schema=fresh_schema) as (client, _):
        run = await wait_for_status(client, calling)
        assert run["status"] == "failed" and run["failure"]["type"] == "interrupted_by_restart"
        assert "no second paid call" in run["failure"]["message"]
        assert run["model_calls"] == 1

        # The other run had never reached the model, so it is safe to start again by itself.
        run = await wait_for_status(client, waiting)
        assert run["status"] == "succeeded" and run["model_calls"] == 1
        assert after.started == 1


async def test_finished_history_is_unchanged_by_a_restart(fresh_schema):
    model = FakeModel(default=answer_reply("Kept."))
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await submit(client, 1)
        before = await wait_for_status(client, run_id)
    async with running_app(model, schema=fresh_schema) as (client, _):
        assert (await client.get(f"/api/runs/{run_id}")).json() == before


async def test_a_finished_run_cannot_be_changed_by_a_late_update(fresh_schema):
    async with running_app(FakeModel(default=answer_reply("Final.")), schema=fresh_schema) as (client, app):
        run_id = await submit(client, 1)
        before = await wait_for_status(client, run_id)
        await app.state.ctx.executor._fail(run_id, "internal_error", "too late")
        assert (await client.get(f"/api/runs/{run_id}")).json() == before
