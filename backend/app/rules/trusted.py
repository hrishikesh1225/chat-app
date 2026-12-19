"""What the rule check may believe about units and dates.

The model says which columns it used. If it also chose the unit, a wrong guess would be
checked against itself and pass. So the unit and the date column come from, in order:
  1. the user's clarification
  2. a unit in the column's own name (length_ms)
  3. the model, only for a column that wasn't flagged; the result then says so
A flagged column the user never explained fails the check.
"""

from __future__ import annotations

from typing import Any

from app.datasets.ambiguity import duration_unit
from app.datasets.context import DatasetContext


def trusted_mapping(mapping: dict[str, Any] | None, context: DatasetContext
                    ) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """(mapping to check with, where each trusted value came from, problems)"""
    m = dict(mapping or {})
    sources: dict[str, str] = {}
    problems: list[str] = []

    if m.get("tracks_table") and m.get("duration"):
        name = f"{m['tracks_table']}.{m['duration']}"
        flag = context.flag_for(name)
        meaning = context.meanings.get(flag["field"] if flag else name)
        if meaning:
            unit, sources["duration_unit"] = duration_unit(meaning), "the user's clarification"
            if unit is None:
                problems.append(f"{name} was clarified as {meaning!r}, which is not a unit this rule can use")
        elif flag:
            unit = None
            problems.append(f"the unit of {name} was never confirmed by the user")
        else:
            unit, sources["duration_unit"] = duration_unit(m["duration"]), "the column's name"
            if unit is None:
                unit, sources["duration_unit"] = m.get("duration_unit"), "the model (not confirmed)"
        if unit:
            m["duration_unit"] = unit

    if m.get("plays_table") and m.get("played_at"):
        flag = context.flag_for(f"{m['plays_table']}.{m['played_at']}")
        if flag and flag["kind"] == "timestamps":
            meaning = (context.meanings.get(flag["field"]) or "").lower()
            named = [c for c in flag["columns"] if c.lower() in meaning]
            if len(named) == 1:
                m["played_at"], sources["played_at"] = named[0], "the user's clarification"
            else:
                problems.append(f"which of {' and '.join(flag['columns'])} to use was never confirmed by the user")
        else:
            sources["played_at"] = "the model"
    return m, sources, problems
