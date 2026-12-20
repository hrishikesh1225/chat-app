"""What the app does when a dataset is too large, or a view too slow, to read in full."""

import copy

from app.agent.loop import _summary
from app.agent.prompts import describe_schema
from app.agent.tools import ToolCallError
from app.datasets.context import build_profile
from data import TABLES, TIMES, music_tools


def test_the_model_is_told_when_a_row_count_is_an_estimate():
    table = copy.deepcopy(TABLES["plays"])
    assert "plays (9 rows" in describe_schema([table])
    assert "about 60000000 rows, an estimate" in describe_schema(
        [{**table, "row_count": 60_000_000, "row_count_exact": False}])
    assert "row count not known" in describe_schema([{**table, "row_count": None, "row_count_exact": False}])


async def test_times_too_slow_to_compare_are_asked_about_and_the_run_goes_on():
    tools = music_tools()
    call = tools.call

    async def slow(name, arguments):
        if name == "run_query":
            raise ToolCallError("query cancelled after 5s")
        return await call(name, arguments)
    tools.call = slow
    profile = await build_profile(tools, "music", [{"table": "tracks"}, {"table": "plays"}])
    assert TIMES in [f["field"] for f in profile["flags"]]


def test_the_steps_do_not_show_an_estimate_as_exact():
    assert _summary({"row_count": 60_000_000, "row_count_exact": False}) == "about 60,000,000 rows"
    assert _summary({"row_count": None, "row_count_exact": False}) == "row count not known"
    assert _summary({"row_count": 1, "row_count_exact": True}) == "1 row"
