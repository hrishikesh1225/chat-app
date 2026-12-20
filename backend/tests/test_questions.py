"""Saving questions, with their rule, and running them."""

import os
import uuid

import pytest

from data import music_tools
from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")
RULE = {"type": "playlist", "listener": "asha_commutes", "window_days": 30, "min_minutes": 28, "max_minutes": 30,
        "unique_by": "artist"}


async def test_save_list_and_run(fresh_schema):
    async with running_app(FakeModel(default=answer_reply("Two.")), schema=fresh_schema) as (client, _):
        r = await client.post("/api/questions", json={"text": " How many? ", "dataset": "music"})
        assert r.status_code == 201
        saved = r.json()
        assert saved["id"] == 3 and saved["text"] == "How many?"  # 1 and 2 come with the app
        run = (await client.post(f"/api/questions/{saved['id']}/runs", json={"origin": "cli"},
                                 headers={"Idempotency-Key": str(uuid.uuid4())})).json()
        await wait_for_status(client, run["id"])
        listed = {q["id"]: q for q in (await client.get("/api/questions")).json()["questions"]}
        assert listed[3]["runs"] == 1 and listed[3]["last_run"]["status"] == "succeeded"


@pytest.mark.parametrize("change", [{"window_days": 0}, {"min_minutes": 40}, {"type": "other"}, {"surprise": 1}])
async def test_a_bad_rule_is_refused_when_saving_and_when_running(fresh_schema, change):
    rule = {**RULE, **change}
    async with running_app(FakeModel(), schema=fresh_schema) as (client, _):
        assert (await client.post("/api/questions", json={"text": "Q", "dataset": "music", "rule": rule})).status_code == 422
        r = await client.post("/api/runs", json={"question": "Q", "dataset": "music", "rule": rule},
                              headers={"Idempotency-Key": "k"})
        assert r.status_code == 422
        assert (await client.get("/api/runs")).json()["runs"] == []


async def test_an_unknown_dataset_is_refused(fresh_schema):
    async with running_app(FakeModel(), schema=fresh_schema) as (client, _):
        assert (await client.post("/api/questions", json={"text": "Q", "dataset": "nope"})).status_code == 422


async def test_each_run_thinks_as_hard_as_asked(fresh_schema):
    """The level reaches the model, is kept in history, and is part of what a retry must match."""
    asked = []

    class Model(FakeModel):
        def with_effort(self, effort):
            asked.append(effort)
            return self

    async with running_app(Model(default=answer_reply()), schema=fresh_schema, tools=music_tools()) as (client, _):
        async def post(key, **body):
            return await client.post("/api/runs", json={"question": "Q?", "dataset": "music", **body},
                                     headers={"Idempotency-Key": key})

        for key, body, expected in [("a", {"effort": "max"}, "max"), ("b", {}, "low")]:
            r = await post(key, **body)
            assert r.status_code == 202 and r.json()["effort"] == expected
            await wait_for_status(client, r.json()["id"])
        assert asked == ["max", "low"]
        assert (await post("a", effort="max")).status_code == 200
        assert (await post("a", effort="low")).status_code == 422
        assert (await post("c", effort="none")).status_code == 422
