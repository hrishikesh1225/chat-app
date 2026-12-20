"""DEMO_MODE: the app without an API key. Scripted replies, but real queries and real checks.

These use the real MCP server and the bundled data, so they are also an end-to-end test of
the whole path: discovery, the question about a field, the queries, the evidence and rule checks."""

import os
import uuid

import pytest

from app.agent.demo import DemoModel, choose_songs
from harness import TERMINAL, running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")
DONE = TERMINAL | {"needs_clarification"}
MEANINGS = {"tracks.length": "milliseconds", "plays.played_at|logged_at": "played_at"}


def demo_app(schema):
    return running_app(DemoModel(delay=0), schema=schema, tools="mcp", demo_mode=True, sarvam_api_key="")


async def ask(client, path="/api/runs", **body):
    r = await client.post(path, json=body, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    run = await wait_for_status(client, r.json()["id"], DONE, timeout=20)
    asked = []
    while run["status"] == "needs_clarification":
        field = run["clarification"]["field"]
        asked.append(field)
        await client.post(f"/api/runs/{run['id']}/clarifications", json={"field": field, "meaning": MEANINGS[field]})
        run = await wait_for_status(client, run["id"], DONE, timeout=20)
    return run, asked


async def test_the_playlist_passes_the_real_rule_check(fresh_schema):
    async with demo_app(fresh_schema) as (client, _):
        run, asked = await ask(client, "/api/questions/1/runs", origin="web")
        assert run["status"] == "succeeded", run["failure"]
        assert sorted(asked) == sorted(MEANINGS)  # it asks, like the real model must
        assert run["rule_check"]["passed"] and 28 * 60_000 <= run["rule_check"]["data"]["total_ms"] <= 30 * 60_000
        assert run["model"] == "demo" and "standalone_question" not in run["answer"]
        again, asked = await ask(client, "/api/questions/1/runs", origin="cli")
        assert again["status"] == "succeeded" and asked == []


async def test_most_played_artists_and_a_follow_up_that_can_be_saved(fresh_schema):
    async with demo_app(fresh_schema) as (client, _):
        first, _asked = await ask(client, "/api/questions/2/runs", origin="web")
        rows = first["answer"]["table"]["rows"]
        assert first["status"] == "succeeded" and len(rows) == 5 and str(rows[0][1]) in first["answer"]["headline"]
        follow, _asked = await ask(client, question="What about the last 7 days?", dataset="music", follows=first["id"])
        full = follow["answer"]["standalone_question"]
        assert "last 7 days" in full and "asha_commutes" in full
        saved = (await client.post("/api/questions", json={"text": full, "dataset": "music"})).json()
        alone, _asked = await ask(client, f"/api/questions/{saved['id']}/runs", origin="cli")
        assert alone["answer"]["table"]["rows"] == follow["answer"]["table"]["rows"]


async def test_other_questions_are_declined_not_made_up(fresh_schema):
    async with demo_app(fresh_schema) as (client, _):
        for question in ("How many tracks are there?", "Make me a 45-minute playlist"):
            run, _asked = await ask(client, question=question, dataset="music")
            assert "demo mode" in run["answer"]["headline"] and "table" not in run["answer"]


async def test_it_is_never_on_by_accident(fresh_schema):
    """Without a key and without DEMO_MODE, a run fails and says why. Nothing is scripted."""
    async with running_app(None, schema=fresh_schema, sarvam_api_key="", demo_mode=False) as (client, app):
        status = (await client.get("/api/status")).json()
        assert status["model"]["demo"] is False and "DEMO_MODE=on" in status["hint"]
        run, _asked = await ask(client, question="Q?", dataset="music")
        assert run["status"] == "failed" and run["failure"]["type"] == "missing_api_key" and run["model"] != "demo"
    async with running_app(None, schema=fresh_schema, sarvam_api_key="", demo_mode=True) as (client, app):
        status = (await client.get("/api/status")).json()
        assert status["model"]["id"] == "demo" and status["status"] == "ok" and "hint" not in status


def test_songs_are_chosen_one_per_artist_within_the_limits():
    songs = [{"id": i, "artist": f"a{i // 2}", "minutes": m} for i, m in enumerate([9.0, 4.0, 9.5, 3.0, 12.0, 11.0, 5.0, 4.5])]
    chosen = choose_songs(songs)
    assert len({s["artist"] for s in chosen}) == len(chosen) and 28.2 <= sum(s["minutes"] for s in chosen) <= 29.8
    assert choose_songs(songs[:2]) == []
