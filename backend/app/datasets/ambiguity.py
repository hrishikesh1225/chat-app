"""Which fields have a meaning the database doesn't state? Decided by code, not by the model.

Asked to spot ambiguity, a model often guesses instead (it sees 214000 and assumes
milliseconds). So discovery flags two kinds of field, with plain rules:

  unit        a number whose name is a quantity but says no unit: length, dur, amount.
              `length_ms` or `price_usd` state theirs, and a column comment counts as
              documentation, so neither is flagged.
  timestamps  two time columns in one table that are usually within an hour of each other
              (played_at, logged_at): two clocks for what looks like the same event. Times
              that are far apart (rental_date, return_date) are different events, not a puzzle.

A flag is only a question waiting to be asked. The user sees it when a query first touches
the field (datasets/context.py), answers once, and the answer is kept for the dataset.
"""

from __future__ import annotations

import re
from typing import Any

_NUMERIC = ("smallint", "integer", "bigint", "numeric", "real", "double precision")

_TIME = ["milliseconds", "seconds", "minutes", "hours", "days"]
_MONEY = ["US dollars", "Indian rupees", "euros", "British pounds"]
_DISTANCE = ["millimetres", "centimetres", "metres", "kilometres", "miles"]
_WEIGHT = ["grams", "kilograms", "pounds"]
_SIZE = ["bytes", "kilobytes", "megabytes"]

QUANTITIES: dict[str, list[str]] = {
    **dict.fromkeys(("length", "len", "duration", "dur", "runtime", "time", "elapsed", "latency"), _TIME),
    **dict.fromkeys(("amount", "amt", "price", "cost", "revenue", "fee", "fare", "salary", "balance"), _MONEY),
    **dict.fromkeys(("distance", "dist", "height", "width", "depth"), _DISTANCE),
    **dict.fromkeys(("weight", "mass"), _WEIGHT),
    "size": _SIZE,
}

# A name containing one of these already says its unit.
_UNIT_WORDS = {
    "ms", "msec", "millis", "milliseconds", "s", "sec", "secs", "seconds", "min", "mins", "minutes",
    "h", "hr", "hrs", "hours", "days", "usd", "inr", "eur", "gbp", "cents", "paise", "dollars", "rupees",
    "mm", "cm", "m", "km", "metres", "meters", "miles", "mi", "g", "kg", "grams", "lb", "lbs", "pounds",
    "bytes", "kb", "mb", "gb", "pct", "percent",
}
# Bookkeeping times, not when the event happened.
_HOUSEKEEPING = {"update", "updated", "modified", "created", "inserted", "deleted", "synced"}

SAME_EVENT_SECONDS = 3600


def words(name: str) -> list[str]:
    """played_at -> [played, at]; trackLength -> [track, length]"""
    return [w for w in re.split(r"[^a-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()) if w]


def _without_minimum(parts: list[str]) -> list[str]:
    """In min_price or min_length, `min` means minimum, not minutes."""
    return parts[1:] if len(parts) > 1 and parts[0] == "min" else parts


def unit_flags(table: dict[str, Any]) -> list[dict[str, Any]]:
    linked = {fk["column"] for fk in table.get("foreign_keys", [])}
    flags = []
    for c in table["columns"]:
        parts = words(c["name"])
        quantity = next((w for w in reversed(parts) if w in QUANTITIES), None)
        if (quantity is None or c["type"] not in _NUMERIC or c.get("comment") or c["name"] in linked
                or "id" in parts or _UNIT_WORDS & set(_without_minimum(parts))):
            continue
        field = f"{table['table']}.{c['name']}"
        options = QUANTITIES[quantity]
        sample = ", ".join(str(s) for s in c.get("samples", [])[:3])
        flags.append({
            "field": field, "kind": "unit", "table": table["table"], "columns": [c["name"]],
            "question": f"What unit is {field} in?" + (f" Example values: {sample}." if sample else ""),
            "options": options, "reason": "a number with no stated unit",
        })
    return flags


def timestamp_candidates(table: dict[str, Any]) -> list[str]:
    """Time columns that might be recording the same event."""
    return [c["name"] for c in table["columns"]
            if (c["type"].startswith("timestamp") or c["type"] == "date")
            and not c.get("comment") and not _HOUSEKEEPING & set(words(c["name"]))]


def timestamp_flag(table: str, columns: list[str]) -> dict[str, Any]:
    named = " or ".join(f"{table}.{c}" for c in columns)
    return {
        "field": table + "." + "|".join(columns), "kind": "timestamps", "table": table, "columns": columns,
        "question": f"Which column says when the event really happened: {named}?",
        "options": columns, "reason": "time columns that are usually close together",
    }


# ---------------------------------------------------------------- reading the answers back

_TO_UNIT = {**dict.fromkeys(("ms", "msec", "millis", "millisecond", "milliseconds"), "ms"),
            **dict.fromkeys(("s", "sec", "secs", "second", "seconds"), "s"),
            **dict.fromkeys(("min", "mins", "minute", "minutes"), "min")}


def duration_unit(text: str | None) -> str | None:
    """'milliseconds', 'in ms', 'length_ms' -> 'ms'. None if it names no unit, or several."""
    found = {_TO_UNIT[w] for w in _without_minimum(words(text or "")) if w in _TO_UNIT}
    return found.pop() if len(found) == 1 else None
