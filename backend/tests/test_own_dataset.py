"""A reviewer's own dataset, with names the app has never seen, through the real path: the attach
command, discovery, the MCP server, the question about an unclear field, and the rule check.

Only the model is scripted. The dataset has to be attached first, so run it with:
    bash scripts/test-own-dataset.sh
"""

import os
import uuid

import pytest

from fakes import FakeModel, tool_reply
from harness import TERMINAL, running_app, wait_for_status

OWN = os.environ.get("OWN_DATASET")
pytestmark = pytest.mark.skipif(not OWN, reason="run by scripts/test-own-dataset.sh, which attaches the dataset")
RULE = {"type": "playlist", "listener": "mira_walks", "window_days": 30, "min_minutes": 28, "max_minutes": 30,
        "unique_by": "artist"}
MAPPING = {"tracks_table": "pieces", "track_id": "ref", "artist": "crew", "duration": "took",
           "plays_table": "spins", "plays_track": "piece", "played_at": "moment", "listener_column": "who",
           "listeners_table": "folk", "listener_id_column": "code", "listener_handle_column": "nick"}
QUERY = tool_reply("run_query", {"dataset": OWN, "sql": "SELECT ref, heading, round(took / 60.0, 1) AS minutes FROM pieces"})
ASK = tool_reply("ask_user_clarification", {"field": "pieces.took", "question": "What unit is it?"})
VALID = ("p1", "p2", "p3", "p4", "p5", "p6", "p7")  # 1,750 s: 29.2 minutes


def playlist(ids, unit):
    return tool_reply("submit_answer", {
        "headline": "Seven songs for the walk.", "kind": "recommendation", "field_mapping": {**MAPPING, "duration_unit": unit},
        "selections": [{"id": i, "reason": "played this month"} for i in ids]})


async def run(schema, answer, meaning):
    model = FakeModel([QUERY, ASK, QUERY], default=answer)
    async with running_app(model, schema=schema, tools="mcp") as (client, _):
        r = await client.post("/api/runs", json={"question": "A playlist for my walk?", "dataset": OWN, "rule": RULE},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        assert r.status_code == 202, r.text
        paused = await wait_for_status(client, r.json()["id"], {"needs_clarification"} | TERMINAL, timeout=20)
        assert paused["status"] == "needs_clarification" and "pieces.took" in paused["clarification"]["question"]
        await client.post(f"/api/runs/{paused['id']}/clarifications", json={"field": "pieces.took", "meaning": meaning})
        return await wait_for_status(client, paused["id"], timeout=20)


async def test_its_structure_is_discovered(fresh_schema):
    async with running_app(FakeModel(), schema=fresh_schema, tools="mcp") as (client, _):
        assert OWN in [d["name"] for d in (await client.get("/api/datasets")).json()["datasets"]]
        tables = (await client.get(f"/api/datasets/{OWN}")).json()["tables"]
        assert {t["table"] for t in tables} == {"crews", "pieces", "folk", "spins"}
        assert {"ref": "text", "took": "integer"}.items() <= {c["name"]: c["type"] for t in tables for c in t["columns"]}.items()


async def test_a_valid_playlist_passes_with_the_unit_the_user_gave(fresh_schema):
    done = await run(fresh_schema, playlist(VALID, "ms"), "seconds")  # the model's own unit is wrong, and ignored
    assert done["status"] == "succeeded", done["rule_check"] or done["failure"]
    assert done["rule_check"]["passed"] and done["rule_check"]["data"]["total_ms"] == 1_750_000


@pytest.mark.parametrize("ids, meaning, broken", [
    (("p1", "p9", *VALID[2:]), "seconds", "artist"),  # two by one crew
    ((*VALID[:6], "p10"), "seconds", "30-day"),  # last played 90 days ago
    (VALID, "milliseconds", "total"),
])
async def test_a_playlist_that_breaks_the_rule_is_caught(fresh_schema, ids, meaning, broken):
    done = await run(fresh_schema, playlist(ids, "s"), meaning)
    assert done["status"] == "succeeded_rule_failed"
    assert any(broken in v for v in done["rule_check"]["violations"]), done["rule_check"]["violations"]
