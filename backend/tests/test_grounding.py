"""No invented columns or figures: an answer must match this run's query results."""

import json

import pytest

from app.agent.grounding import answer_problems
from app.agent.loop import GROUNDING_REPAIRS
from fakes import tool_reply
from test_loop import Run

RESULT = {"columns": ["category", "rentals", "revenue", "score"],
          "sources": [["category.name"], ["rental rows"], ["payment.amount"], []],  # score was typed into the SQL
          "rows": [["Action", 1112, 4375.85, 42], ["Comedy", 941, 4383.58, 42]], "row_count": 2}


def check(answer, *results, question="Compare the 2 categories", rule=None):
    messages = [{"role": "user", "content": question},
                *({"role": "tool", "tool_call_id": "c", "content": json.dumps(r)} for r in results or (RESULT,))]
    return answer_problems({"headline": "Comedy leads.", **answer}, messages, rule)


def table(*columns, rows):
    return {"table": {"columns": [{"label": c.title(), "column": c} for c in columns], "rows": rows}}


def test_a_matching_answer_passes_and_shows_its_sources():
    answer = table("category", "revenue", rows=[["Comedy", 4383.6], ["Action", "4,375.85"]])
    assert check({**answer, "headline": "Comedy earned 4,384, ahead of Action at 4,375.9."}) == []
    assert [c["sources"] for c in answer["table"]["columns"]] == [["category.name"], ["payment.amount"]]


@pytest.mark.parametrize("answer, problem", [
    (table("category", "mood", rows=[["Action", "happy"]]), 'the column "Mood" is not in any query result'),
    (table("category", "score", rows=[["Action", 42]]), 'the column "Score" is not in any query result'),
    ({"table": {"columns": [{"label": "Mood"}], "rows": []}}, 'the column "Mood"'),
    (table("category", "revenue", rows=[["Action", 4400]]), "4400 is not in the query result column"),
    (table("category", "revenue", rows=[["Action", 4383.58]]), "not next to 'Action'"),
    (table("category", "revenue", rows=[["Action"]]), "must have 2 values"),
    ({"headline": "Comedy earned 5,120."}, "5,120 in the headline"),
    ({"headline": "Both scored 42."}, "42 in the headline"),
    ({"notes": "Based on 16,049 payments."}, "16,049 in the notes"),
    ({"selections": [{"id": "Drama", "reason": "x"}]}, "the id 'Drama'"),
    ({"selections": [{"id": "Action", "reason": "x", "values": {"mood": "happy"}}]}, "mood = 'happy'"),
    ({"selections": [{"id": "Action", "reason": "rented 999 times"}]}, "999 in the reason"),
    ({"selections": [{"id": "Action", "label": "Horror", "reason": "x"}]}, "the label 'Horror'"),
])
def test_anything_not_in_the_results_is_refused(answer, problem):
    assert problem in "; ".join(check(answer))


def test_figures_may_come_from_the_question_the_rule_names_and_row_counts():
    assert check({"headline": "For night_owl_47, 3 categories in the last 30 days, 28 to 29 minutes, on 2026-12-20."},
                 {**RESULT, "rows": [*RESULT["rows"], ["2026-12-20T10:00:00", 1, 1, 1]]},
                 question="Last 30 days?", rule={"min_minutes": 28, "max_minutes": 29}) == []


def test_a_row_may_combine_two_queries_that_share_its_name():
    other = {"columns": ["category", "films"], "sources": [["category.name"], ["film rows"]], "rows": [["Action", 64]]}
    assert check(table("category", "revenue", "films", rows=[["Action", 4375.85, 64]]), RESULT, other) == []


async def test_the_loop_sends_it_back_and_the_fixed_answer_is_kept():
    query = tool_reply("run_query", {"sql": "SELECT count(*) FROM tracks"})  # the fake result is 1556
    run = Run([query, tool_reply("submit_answer", {"headline": "There are 1,600 tracks.", "kind": "other"}),
               tool_reply("submit_answer", {"headline": "There are 1,556 tracks.", "kind": "other"})])
    result = await run.go()
    assert result.status == "succeeded" and result.answer["headline"] == "There are 1,556 tracks."
    assert "1,600 in the headline" in run.sent(2)[-1]["content"]


async def test_an_answer_that_stays_unbacked_is_never_shown():
    run = Run([tool_reply("submit_answer", {"headline": "There are 1,600 tracks.", "kind": "other"})
               for _ in range(GROUNDING_REPAIRS + 1)])
    result = await run.go()
    assert result.status == "failed" and result.failure[0] == "unbacked_answer" and result.answer is None


def test_a_typed_list_of_ids_can_find_a_row_but_is_never_evidence():
    looked_up = {"columns": ["id"], "sources": [["tracks.id"]], "rows": [[7]]}
    joined = {"columns": ["track_id", "pos", "plays"], "sources": [[], [], ["plays rows"]], "rows": [[7, 1, 5], [8, 2, 6]]}
    pick = lambda id_, **values: {"selections": [{"id": id_, "reason": "x", "values": values}]}  # noqa: E731
    assert check(pick("7", plays=5), looked_up, joined) == []
    assert "pos = 1" in check(pick("7", pos=1), looked_up, joined)[0]
    assert "the id '8'" in check(pick("8", plays=6), looked_up, joined)[0]


def test_an_answer_cannot_give_a_unit_nobody_stated():
    answer = table("category", "revenue", rows=[["Action", 4375.85]])
    messages = [{"role": "tool", "tool_call_id": "c", "content": json.dumps(RESULT)}]
    answer["table"]["columns"][1]["unit"] = "US dollars"
    full = {"headline": "Action.", **answer}
    assert "nothing states the unit of payment.amount" in answer_problems(full, messages, None, lambda s: True)[0]
    assert answer_problems(full, messages, None, lambda s: False) == []
    answer["table"]["columns"][1]["unit"] = "rentals"
    assert answer_problems(full, messages, None, lambda s: True) == []
