"""Follow-up questions: what a run is told about the chat it continues.

A follow-up is a run like any other, with its own status, trace and answer, that names the run it
`follows`. Before it starts, the earlier questions are put in front of it with the answers given and
the queries behind them, so "what about jazz?" has a meaning.

Earlier answers give meaning, never evidence. Their figures may be out of date, and the evidence
check (agent/grounding.py) only accepts results from this run, so every figure is queried again.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

MAX_TURNS = 6  # earlier questions the model is shown
MAX_QUESTIONS = MAX_TURNS + 1  # so a chat stops where the model would start to forget
MAX_ROWS = 30
MAX_QUERIES = 3
MAX_SQL_CHARS = 1500


async def earlier_turns(conn: AsyncConnection, run_id: UUID | None) -> list[dict[str, Any]]:
    """The run this one follows and those before it, oldest first."""
    cur = await conn.execute(
        """
        WITH RECURSIVE chain AS (
            SELECT r.*, 1 AS back FROM runs r WHERE id = %s
            UNION ALL
            SELECT r.*, c.back + 1 FROM chain c JOIN runs r ON r.id = c.follows WHERE c.back < %s
        )
        SELECT id, question, rule, answer, failure, messages FROM chain ORDER BY back DESC
        """, (run_id, MAX_TURNS))
    return await cur.fetchall()


async def questions_so_far(conn: AsyncConnection, run_id: UUID) -> int:
    """How many questions lead up to and include this run. Counting back from the run followed,
    not across the chat, means a retry of the last question allowed is still allowed."""
    cur = await conn.execute(
        """
        WITH RECURSIVE chain AS (
            SELECT id, follows FROM runs WHERE id = %s
            UNION ALL SELECT r.id, r.follows FROM chain c JOIN runs r ON r.id = c.follows
        )
        SELECT count(*) AS n FROM chain
        """, (run_id,))
    return (await cur.fetchone())["n"]


def _queries(messages: list[dict[str, Any]]) -> list[str]:
    """The last few queries of that run itself (its messages start with the turns before it)."""
    start = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0)
    out = []
    for m in messages[start:]:
        for call in m.get("tool_calls") or []:
            if call["function"]["name"] == "run_query":
                try:
                    out.append(" ".join(str(json.loads(call["function"]["arguments"]).get("sql", "")).split()))
                except (ValueError, AttributeError):
                    pass
    return [q[:MAX_SQL_CHARS] for q in out[-MAX_QUERIES:] if q]


def as_messages(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each earlier turn as the model would have seen it: question, submit_answer call, outcome."""
    out: list[dict[str, Any]] = []
    for n, t in enumerate(turns, 1):
        out.append({"role": "user", "content": t["question"]})
        answer = t["answer"]
        if not answer:
            why = (t["failure"] or {}).get("message", "it did not finish")
            out.append({"role": "assistant", "content": f"(No answer was given: {why})"})
            continue
        shown = {k: v for k, v in answer.items() if k != "field_mapping"}
        if isinstance(shown.get("table"), dict):
            table = shown["table"]
            shown["table"] = {"columns": [{k: v for k, v in c.items() if k != "sources"} for c in table["columns"]],
                              "rows": table["rows"][:MAX_ROWS]}
        call_id = f"earlier-{n}"
        out.append({"role": "assistant", "content": "", "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": "submit_answer", "arguments": json.dumps(shown, ensure_ascii=False)}}]})
        note = "This answer was shown to the user. Its figures may be out of date: query again for any you need."
        if t["rule"]:
            note += f" It had to satisfy this rule: {json.dumps(t['rule'], sort_keys=True)}."
        queries = _queries(t["messages"] or [])
        if queries:
            note += " Queries behind it:\n" + "\n".join(queries)
        out.append({"role": "tool", "tool_call_id": call_id, "content": note})
    return out
