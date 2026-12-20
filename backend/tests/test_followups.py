"""Follow-up questions: the chat is remembered, but earlier answers are never evidence."""

import os
import uuid

import pytest

from app.runs.chat import MAX_QUESTIONS
from data import music_tools
from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")
COUNT = tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"})  # returns 3


async def ask(client, question, key=None, **body):
    return await client.post("/api/runs", json={"question": question, "dataset": "music", **body},
                             headers={"Idempotency-Key": key or str(uuid.uuid4())})


async def test_a_follow_up_sees_the_chat_so_far(fresh_schema):
    model = FakeModel([COUNT, answer_reply("There are 3 tracks."), answer_reply("Second."), answer_reply("Third."), answer_reply()])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        first = (await ask(client, "How many tracks?")).json()
        assert first["chat_id"] == first["id"] and first["follows"] is None
        await wait_for_status(client, first["id"])
        second = (await ask(client, "And albums?", follows=first["id"])).json()
        await wait_for_status(client, second["id"])
        third = (await ask(client, "Why?", follows=second["id"])).json()
        await wait_for_status(client, third["id"])
        assert second["chat_id"] == third["chat_id"] == first["id"]

        sent = model.calls[3]
        assert [m["content"] for m in sent if m["role"] == "user"] == ["How many tracks?", "And albums?", "Why?"]
        assert "There are 3 tracks." in sent[2]["tool_calls"][0]["function"]["arguments"]
        assert "SELECT count(*) FROM tracks" in sent[3]["content"]

        chat = (await client.get(f"/api/runs?chat_id={first['id']}")).json()["runs"]
        assert [r["id"] for r in chat] == [third["id"], second["id"], first["id"]]
        other = (await ask(client, "New chat")).json()
        await wait_for_status(client, other["id"])
        assert [m["content"] for m in model.calls[4] if m["role"] == "user"] == ["New chat"]


async def test_an_earlier_answers_figures_must_be_queried_again(fresh_schema):
    model = FakeModel([COUNT, answer_reply("There are 3 tracks."), answer_reply("Still 3."), COUNT, answer_reply("Still 3.")])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        first = (await ask(client, "How many tracks?")).json()
        await wait_for_status(client, first["id"])
        second = await wait_for_status(client, (await ask(client, "Sure?", follows=first["id"])).json()["id"])
        assert second["status"] == "succeeded" and model.started == 5
        assert "3 in the headline" in model.calls[3][-1]["content"]


async def test_what_can_be_followed(fresh_schema):
    model = FakeModel(default=answer_reply(), hold=True)
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        first = (await ask(client, "One?")).json()
        await model.wait_until(lambda: model.held == 1)
        assert (await ask(client, "Two?", follows=first["id"])).status_code == 409
        model.release_all()
        await wait_for_status(client, first["id"])
        assert (await ask(client, "Two?", follows=str(uuid.uuid4()))).status_code == 404
        assert (await ask(client, "Two?", follows=first["id"], dataset="nope")).status_code == 422
        a = await ask(client, "Two?", key="k", follows=first["id"])
        b = await ask(client, "Two?", key="k", follows=first["id"])
        assert (a.status_code, b.status_code) == (202, 200) and a.json()["id"] == b.json()["id"]
        assert (await ask(client, "Two?", key="k")).status_code == 422  # same key, but not a follow-up
        await model.wait_until(lambda: model.held == 1)
        model.release_all()
        await wait_for_status(client, a.json()["id"])


async def test_a_chat_stops_where_the_model_would_start_to_forget(fresh_schema):
    model = FakeModel(default=answer_reply())
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        before, ids = None, []
        for n in range(MAX_QUESTIONS):
            r = await ask(client, f"Question {n}?", key=f"q{n}", **({"follows": before} if before else {}))
            assert r.status_code == 202
            before = r.json()["id"]
            ids.append(before)
            await wait_for_status(client, before)
        seen = [m["content"] for m in model.calls[-1] if m["role"] == "user"]
        assert seen == [f"Question {n}?" for n in range(MAX_QUESTIONS)]  # the last one still sees everything
        full = await ask(client, "One more?", follows=before)
        assert full.status_code == 409 and full.json()["error"] == "chat_full"
        retry = await ask(client, f"Question {MAX_QUESTIONS - 1}?", key=f"q{MAX_QUESTIONS - 1}", follows=ids[-2])
        assert retry.status_code == 200 and retry.json()["id"] == before


async def test_a_follow_up_can_carry_its_full_question(fresh_schema):
    """Optional: a missing or unusable one never costs the user the answer."""
    def answer(**extra):
        return tool_reply("submit_answer", {"headline": "Done.", "kind": "other", **extra})

    model = FakeModel([answer(), answer(standalone_question="How many jazz tracks since 1999?"), answer(standalone_question=["x"]),
                       answer(standalone_question=" ")])
    async with running_app(model, schema=fresh_schema, tools=music_tools()) as (client, _):
        before, kept = None, []
        for n in range(4):
            r = await ask(client, f"Question {n}?", **({"follows": before} if before else {}))
            run = await wait_for_status(client, r.json()["id"])
            assert run["status"] == "succeeded" and model.started == n + 1
            kept.append(run["answer"].get("standalone_question"))
            before = run["id"]
        assert kept == [None, "How many jazz tracks since 1999?", None, None]
