"""Which fields get flagged, which queries are stopped, and what the rule check may trust."""

import pytest

from app.datasets.ambiguity import duration_unit, timestamp_candidates, timestamp_flag, unit_flags
from app.datasets.context import DatasetContext
from app.rules.trusted import trusted_mapping
from data import LENGTH, TABLES, TIMES, col


def flagged(*columns, fks=()):
    return [f["columns"][0] for f in unit_flags({"table": "t", "columns": list(columns), "foreign_keys": list(fks)})]


def test_quantities_without_a_unit_are_flagged():
    assert flagged(col("length"), col("dur"), col("amount", "numeric"), col("trackLength"), col("min_price")) == [
        "length", "dur", "amount", "trackLength", "min_price"]


def test_clear_fields_are_not_flagged():
    assert flagged(col("length_ms"), col("price_usd"), col("release_year"), col("id"), col("play_count"),
                   col("length", "text"), col("size_id"), col("duration", comment="in seconds")) == []


def test_bookkeeping_times_are_not_candidates():
    table = {"columns": [col("played_at", "timestamp with time zone"), col("last_update", "timestamp with time zone"),
                         col("created_at", "timestamp with time zone"), col("heard_on", "date")]}
    assert timestamp_candidates(table) == ["played_at", "heard_on"]


CONTEXT = DatasetContext("music", list(TABLES.values()),
                         unit_flags(TABLES["tracks"]) + [timestamp_flag("plays", ["played_at", "logged_at"])])


@pytest.mark.parametrize("sql,field", [
    ("SELECT sum(length) FROM tracks", LENGTH),
    ('SELECT t."length" FROM tracks t', LENGTH),
    ("SELECT * FROM tracks", LENGTH),
    ("SELECT t.* FROM tracks t", LENGTH),
    ("SELECT count(*) FROM plays WHERE played_at > now() - interval '30 days'", TIMES),
    ("SELECT count(*) FROM tracks", None),
    ("SELECT title, length(title) FROM tracks", None),     # the function, not the column
    ("SELECT id FROM tracks WHERE title = 'length'", None),  # a word in a string
    ("SELECT 2 * 3 FROM tracks", None),
])
def test_which_queries_touch_an_unclear_field(sql, field):
    flag = CONTEXT.touched_unanswered(sql)
    assert (flag and flag["field"]) == field


def test_an_answered_field_is_no_longer_stopped():
    context = DatasetContext("music", [], CONTEXT.flags, {LENGTH: "milliseconds"})
    assert context.touched_unanswered("SELECT length FROM tracks") is None


def test_the_question_names_the_field_even_if_the_model_worded_it_badly():
    known, asked = CONTEXT.clarification({"field": "plays.logged_at", "question": "which one?"})
    assert known is None and asked["field"] == TIMES
    assert "plays.played_at" in asked["question"] and "plays.logged_at" in asked["question"]


@pytest.mark.parametrize("text,unit", [("milliseconds", "ms"), ("it's in seconds", "s"), ("length_ms", "ms"),
                                       ("minutes", "min"), ("min_length", None), ("furlongs", None),
                                       ("seconds or minutes", None), (None, None)])
def test_reading_a_unit(text, unit):
    assert duration_unit(text) == unit


MAPPING = {"tracks_table": "tracks", "duration": "length", "duration_unit": "s", "plays_table": "plays",
           "played_at": "logged_at"}


def test_the_users_answers_override_the_models_unit_and_date_column():
    context = DatasetContext("music", [], CONTEXT.flags, {LENGTH: "milliseconds", TIMES: "played_at"})
    mapping, sources, problems = trusted_mapping(MAPPING, context)
    assert not problems
    assert mapping["duration_unit"] == "ms" and mapping["played_at"] == "played_at"
    assert set(sources.values()) == {"the user's clarification"}


def test_unconfirmed_fields_fail_the_check():
    _, _, problems = trusted_mapping(MAPPING, CONTEXT)
    assert len(problems) == 2 and all("never confirmed" in p for p in problems)


def test_a_unit_in_the_columns_name_beats_the_model():
    mapping, sources, _ = trusted_mapping({**MAPPING, "duration": "length_ms", "played_at": "x"}, DatasetContext("m"))
    assert mapping["duration_unit"] == "ms" and sources["duration_unit"] == "the column's name"


GYM = DatasetContext("gym", [{"table": "sessions", "foreign_keys": [], "columns": [
    col("sid"), col("effort", samples=[2400]), col("rest_s"), col("note", "text"), col("load", comment="in kg")]}])


@pytest.mark.parametrize("sql, stopped", [
    ("SELECT sum(effort)/60.0 FROM sessions", True),
    ("SELECT round(avg(s.effort)::numeric / 60000, 1) FROM sessions s", True),
    ("SELECT began + effort * interval '1 second' FROM sessions", True),
    ("SELECT 60 * sum(s.effort) FROM sessions s", True),
    ("SELECT sum(effort) FROM sessions", False),            # no unit assumed
    ("SELECT sum(rest_s)/60.0, sum(load)/1000 FROM sessions", False),  # the name or comment says it
    ("SELECT count(effort)/60.0 FROM sessions", False),     # a count, not a measurement
    ("SELECT effort / 100 FROM sessions", False),
])
def test_converting_a_number_with_no_stated_unit_means_asking_whatever_its_name(sql, stopped):
    flag = GYM.touched_unanswered(sql)
    assert (flag and flag["field"]) == ("sessions.effort" if stopped else None)
    known = DatasetContext("gym", GYM.tables, [], {"sessions.effort": "seconds"})
    assert known.touched_unanswered(sql) is None


def test_which_units_need_a_known_source():
    assert GYM.unit_unknown("sessions.effort") and not GYM.unit_unknown("sessions.rest_s")
    assert not GYM.unit_unknown("sessions rows") and not GYM.unit_unknown("sessions.note")


def test_an_unlisted_field_is_asked_about_by_its_full_name():
    known, asked = GYM.clarification({"field": "effort", "question": "unit?"})
    assert known is None and asked["field"] == "sessions.effort" and "2400" in asked["question"]


def test_a_column_written_with_its_table_is_read_as_the_plain_column():
    """`listeners.id` in the mapping is `id`, and writing a flagged field that way doesn't dodge its flag."""
    context = DatasetContext("music", [], [{"field": "tracks.length", "kind": "unit", "table": "tracks", "columns": ["length"]}], {})
    written = {"tracks_table": "tracks", "track_id": "tracks.id", "artist": "artist_id", "duration": "tracks.length",
               "duration_unit": "ms", "listeners_table": "public.listeners", "listener_id_column": "listeners.id",
               "listener_handle_column": "other.handle"}
    mapping, _, problems = trusted_mapping(written, context)
    assert (mapping["track_id"], mapping["duration"], mapping["listener_id_column"]) == ("id", "length", "id")
    assert mapping["listener_handle_column"] == "other.handle"  # another table's column is not ours to rewrite
    assert problems == ["the unit of tracks.length was never confirmed by the user"]
