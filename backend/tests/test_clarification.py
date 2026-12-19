"""Clarification, end to end through the API: the run pauses, holds no model slot, continues
with the answer, and never asks again for that dataset."""

import asyncio
import os
import uuid

import pytest

from data import LENGTH, music_tools
from fakes import FakeModel, answer_reply, tool_reply
from harness import TERMINAL, running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

SUM = tool_reply("run_query", {"dataset": "music", "sql": "SELECT sum(length) FROM tracks"})
ASK = tool_reply("ask_user_clarification", {"field": LENGTH, "question": "Unit?"})


async def submit(client, origin="web"):
    r = await client.post("/api/runs", json={"question": "Total length?", "dataset": "music", "origin": origin},
                          headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202
    return r.json()["id"]


async def test_pause_answer_continue_and_remember(fresh_schema):
    model, tools = FakeModel([SUM, ASK, SUM, answer_reply("10 minutes.")]), music_tools()
    async with running_app(model, schema=fresh_schema, tools=tools) as (client, app):
        run_id = await submit(client)
        run = await wait_for_status(client, run_id, TERMINAL | {"needs_clarification"})
        assert run["status"] == "needs_clarification"
        assert LENGTH in run["clarification"]["question"] and "milliseconds" in run["clarification"]["options"]
        assert app.state.ctx.gate.in_flight == 0
        # The query before the question was refused by code, not left to the model's judgement.
        assert not [a for n, a in tools.calls if n == "run_query" and "sum(length)" in a["sql"]]

        r = await client.post(f"/api/runs/{run_id}/clarifications", json={"field": LENGTH, "meaning": "milliseconds"})
        assert r.status_code == 200
        run = await wait_for_status(client, run_id)
        assert run["status"] == "succeeded" and run["model_calls"] == 4
        assert [a for n, a in tools.calls if n == "run_query" and "sum(length)" in a["sql"]]
        roles = [(m["role"], m.get("tool_call_id")) for m in model.calls[2]]
        assert roles[-1] == ("tool", ASK.tool_calls[0].id)
        assert "milliseconds" in model.calls[2][-1]["content"]

        # A later run, from the command line, knows the answer and isn't stopped.
        model.script.extend([SUM, answer_reply()])
        run = await wait_for_status(client, await submit(client, "cli"))
        assert run["status"] == "succeeded"
        assert f"{LENGTH}: milliseconds" in model.calls[-1][0]["content"]


async def test_two_simultaneous_answers_continue_the_run_once(fresh_schema):
    model = FakeModel([ASK, answer_reply()])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        run_id = await submit(client)
        await wait_for_status(client, run_id, {"needs_clarification"})
        replies = await asyncio.gather(*(client.post(f"/api/runs/{run_id}/clarifications",
                                                     json={"field": LENGTH, "meaning": "seconds"}) for _ in range(5)))
        assert sorted(r.status_code for r in replies) == [200, 409, 409, 409, 409]
        await wait_for_status(client, run_id)
        assert model.started == 2


async def test_an_answer_about_another_field_is_refused(fresh_schema):
    async with running_app(FakeModel([ASK]), schema=fresh_schema, tools=music_tools()) as (client, _):
        run_id = await submit(client)
        await wait_for_status(client, run_id, {"needs_clarification"})
        r = await client.post(f"/api/runs/{run_id}/clarifications", json={"field": "tracks.title", "meaning": "x"})
        assert r.status_code == 409


async def test_a_paused_run_survives_a_restart(fresh_schema):
    model = FakeModel([ASK, answer_reply()])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        run_id = await submit(client)
        await wait_for_status(client, run_id, {"needs_clarification"})
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "needs_clarification"
        await client.post(f"/api/runs/{run_id}/clarifications", json={"field": LENGTH, "meaning": "seconds"})
        assert (await wait_for_status(client, run_id))["status"] == "succeeded"


async def test_a_wrong_answer_can_be_forgotten_and_is_asked_again(fresh_schema):
    model = FakeModel([ASK, answer_reply(), ASK])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        first = await submit(client)
        await wait_for_status(client, first, {"needs_clarification"})
        await client.post(f"/api/runs/{first}/clarifications", json={"field": LENGTH, "meaning": "seconds"})
        await wait_for_status(client, first)

        url = "/api/datasets/music/clarifications"
        assert (await client.delete(url, params={"field": LENGTH})).status_code == 200
        assert (await client.delete(url, params={"field": LENGTH})).status_code == 404

        run = await wait_for_status(client, await submit(client), TERMINAL | {"needs_clarification"})
        assert run["status"] == "needs_clarification"
