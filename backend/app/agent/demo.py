"""A scripted stand-in for the model, so the app can be tried without an API key (DEMO_MODE=on).

Only the model is replaced. The queries run on the real data through the MCP server, unclear
fields are still asked about, and the evidence and rule checks judge the answer as they would
the model's. It knows two questions on the bundled music data, the saved ones, and the second
for other periods ("What about the last 7 days?"). To anything else it says it can't answer.

Runs record the model used, so history shows which answers came from here.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from app.agent.model import ModelReply, ToolCall

MODEL_ID = "demo"
LISTENER = "asha_commutes"
WINDOW = ("FROM plays p JOIN listeners l ON l.id = p.listener_id JOIN tracks t ON t.id = p.track_id "
          f"JOIN artists a ON a.id = t.artist_id WHERE l.handle = '{LISTENER}' "
          "AND p.played_at >= now() - interval '{days} days'")
MAPPING = {"tracks_table": "tracks", "track_id": "id", "artist": "artist_id", "duration": "length", "duration_unit": "ms",
           "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at", "listener_column": "listener_id",
           "listeners_table": "listeners", "listener_id_column": "id", "listener_handle_column": "handle"}

Call = tuple[str, dict[str, Any], str]  # tool, arguments, narration


class DemoModel:
    configured = True
    model_id = MODEL_ID

    def __init__(self, delay: float = 1.0):
        self.delay = delay  # about what a real call takes, so waiting and live steps can be seen

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply:
        await asyncio.sleep(self.delay)
        name, arguments, note = next_call(messages)
        call = ToolCall(id=f"demo-{len(messages)}", name=name, arguments=json.dumps(arguments))
        return ModelReply(content=note or None, tool_calls=[call], finish_reason="tool_calls")


def next_call(messages: list[dict[str, Any]]) -> Call:
    """What to do next, worked out from the conversation alone, as a real model must."""
    asked = [i for i, m in enumerate(messages) if m["role"] == "user"]
    question = messages[asked[-1]]["content"]
    earlier = [messages[i]["content"] for i in asked[:-1]]
    replies = [m["content"] for m in messages[asked[-1] + 1:] if m["role"] == "tool"]

    if replies and replies[-1].startswith("Error"):
        unclear = re.search(r'ask_user_clarification with field "([^"]+)"', replies[-1])
        if unclear:
            return ("ask_user_clarification", {"field": unclear[1], "question": f"What does {unclear[1]} mean?"},
                    "The database doesn't say what this field means, so I have to ask.")
        return _other("The demo's query failed. The steps show the error.")

    results = [r for r in map(_rows, replies) if r is not None]
    music = 'The dataset is "music"' in messages[0]["content"]
    days = _days(question)
    if music and _is_playlist(question):
        return _playlist(results)
    if music and days and (_is_top_artists(question) or any(_is_top_artists(q) for q in earlier)):
        return _top_artists(days, results, follow_up=bool(earlier))
    return _other("This is demo mode, without a model, so only the saved questions can be answered, and the one about "
                  "artists for another period, such as the last week. Add a Sarvam API key to ask anything else.")


def _rows(content: str) -> list[dict[str, Any]] | None:
    try:
        data = json.loads(content)
        return [dict(zip(data["columns"], row)) for row in data["rows"]]
    except (ValueError, TypeError, KeyError):
        return None


def _days(question: str) -> int | None:
    found = re.search(r"last (\d{1,3}) days", question, re.I)
    if found:
        return int(found[1]) or None
    return 7 if re.search(r"last week", question, re.I) else 30 if re.search(r"last month", question, re.I) else None


def _is_playlist(question: str) -> bool:
    minutes = re.findall(r"(\d+)[- ]min", question, re.I)
    return "playlist" in question.lower() and set(minutes) == {"30"}


def _is_top_artists(question: str) -> bool:
    return bool(re.search(r"(most[- ]played|top) .*artists?|artists? .*(most|top)", question, re.I)) and not _is_playlist(question)


def _other(headline: str) -> Call:
    return "submit_answer", {"headline": headline, "kind": "other"}, ""


def _query(sql: str, note: str) -> Call:
    return "run_query", {"dataset": "music", "sql": " ".join(sql.split())}, note


# ---------------------------------------------------------------- the two questions


def _top_artists(days: int, results: list[list[dict[str, Any]]], *, follow_up: bool) -> Call:
    if not results:
        return _query(f"SELECT a.name AS artist, count(*) AS plays {WINDOW.format(days=days)} "
                      "GROUP BY a.id, a.name ORDER BY plays DESC, artist LIMIT 5", "Counting plays for each artist.")
    rows = results[-1]
    if not rows:
        return _other("Asha played nothing in that period.")
    top = [r["artist"] for r in rows if r["plays"] == rows[0]["plays"]]
    lead = (f"{top[0]} was played most, with {rows[0]['plays']} plays" if len(top) == 1
            else f"{', '.join(top[:-1])} and {top[-1]} were played most, with {rows[0]['plays']} plays each")
    answer = {
        "headline": f"{lead}, in the last {days} days.", "kind": "comparison",
        "table": {"columns": [{"label": "Artist", "column": "artist"}, {"label": "Plays", "column": "plays"}],
                  "rows": [[r["artist"], r["plays"]] for r in rows]}}
    if follow_up:
        answer["standalone_question"] = (f"I'm Asha (listener handle {LISTENER}). Who were my 5 most-played artists in the "
                                         f"last {days} days, and how many plays did each get?")
    return "submit_answer", answer, ""


def _playlist(results: list[list[dict[str, Any]]]) -> Call:
    if not results:
        return _query(f"""
            WITH recent AS (SELECT t.artist_id, count(*) AS n {WINDOW.format(days=2)} GROUP BY t.artist_id),
            songs AS (SELECT t.id, t.title, a.name AS artist, t.length, t.artist_id, count(*) AS plays
                      {WINDOW.format(days=30)} GROUP BY t.id, t.title, a.name, t.length, t.artist_id),
            ranked AS (SELECT s.id, s.title, s.artist, s.length, r.n,
                              row_number() OVER (PARTITION BY s.artist_id ORDER BY s.plays DESC, s.id) AS choice
                       FROM songs s JOIN recent r ON r.artist_id = s.artist_id)
            SELECT id, title, artist, n AS recent_plays, round(length / 60000.0, 2) AS minutes
            FROM ranked WHERE choice <= 6 ORDER BY n DESC, artist, choice LIMIT 150""",
                      "Looking for songs by the artists played most in the last two days.")
    chosen = choose_songs(results[0])
    if not chosen:
        return _other("No combination of these songs fits the limits.")
    if len(results) == 1:
        ids = ", ".join(str(s["id"]) for s in chosen)
        return _query(f"""SELECT t.id, t.title, a.name AS artist, round(t.length / 60000.0, 1) AS duration_min,
                          round(sum(t.length) OVER () / 60000.0, 1) AS total_min
                          FROM tracks t JOIN artists a ON a.id = t.artist_id WHERE t.id IN ({ids})""",
                      "Checking the exact total of one combination.")
    exact = {r["id"]: r for r in results[1]}
    total = results[1][0]["total_min"]
    return "submit_answer", {
        "headline": f"{len(chosen)} songs, {total} minutes in all, starting with {chosen[0]['artist']}, "
                    "the artist you've played most in the last 2 days.",
        "kind": "recommendation", "field_mapping": MAPPING,
        "selections": [{"id": str(s["id"]), "label": f"{s['title']} by {s['artist']}",
                        "reason": f"{s['artist']} had {s['recent_plays']} play{'' if s['recent_plays'] == 1 else 's'} "
                                  "in the last 2 days",
                        "values": {"duration_min": exact[s["id"]]["duration_min"]}} for s in chosen]}, ""


def choose_songs(songs: list[dict[str, Any]], low: float = 28.2, high: float = 29.8) -> list[dict[str, Any]]:
    """One song from each of the first few artists, in order, with a total in range."""
    artists: dict[str, list[dict[str, Any]]] = {}
    for s in songs:
        artists.setdefault(s["artist"], []).append(s)
    groups = list(artists.values())

    def extend(chosen: list, total: float, size: int) -> list:
        if len(chosen) == size:
            return chosen if total >= low else []
        for s in groups[len(chosen)]:
            length = float(s["minutes"])
            if total + length <= high and (found := extend([*chosen, s], total + length, size)):
                return found
        return []

    for size in range(min(10, len(groups)), 2, -1):
        if found := extend([], 0.0, size):
            return found
    return []
