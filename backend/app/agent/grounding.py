"""Is every column and figure in an answer backed by a query result from this run?

The prompt asks for this; here it is enforced. Evidence is the run's own run_query results, read
back from the stored messages, minus columns the MCP server says were typed into the SQL.

  table       each column names the result column it shows, and each row's cells must sit together
              in result rows (cells may come from two queries if the rows share a name or id)
  selections  each id, its label, and each named value next to it, must be in a result
  text        each figure in the headline, notes and reasons must be a result value, rounded at
              most, or a number from the question

Numbers match at the precision shown: 29.4 matches 29.41. Nothing else is converted, so units
have to be converted in SQL, where the trace shows it.

Not covered: whether words describe a figure correctly, and numbers written as words. Each table
column keeps its `sources` (real table.column names) so a reader can check what a label means.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from app.datasets.ambiguity import is_physical

# Not part of a name (night_owl_47), an id or a longer number.
_NUMBER = re.compile(r"(?<![\w.,-])-?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?(?!\w)|(?<![\w.,])-?\d+(?:\.\d+)?(?!\w)")
MAX_PROBLEMS = 6


@dataclass
class Result:
    columns: list[str]
    sources: list[list[str]]
    rows: list[list[Any]]  # typed-in columns removed
    typed: list[list[Any]]  # the typed-in cells of the same rows: never evidence, only help find a row


def results(messages: list[dict[str, Any]]) -> list[Result]:
    """Every run_query result in the conversation, newest first."""
    out = []
    for m in messages:
        if m.get("role") != "tool":
            continue
        try:
            data = json.loads(m["content"])
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list) or "sources" not in data:
            continue
        real = [i for i, s in enumerate(data["sources"]) if s]
        out.append(Result([data["columns"][i] for i in real], [data["sources"][i] for i in real],
                          [[r[i] for i in real] for r in data["rows"]],
                          [[v for i, v in enumerate(r) if i not in real] for r in data["rows"]]))
    return out[::-1]


def _number(v: Any) -> tuple[float, int] | None:
    """(value, decimals shown), for a number or a string that is only a number."""
    if isinstance(v, bool) or v is None:
        return None
    text = str(v).strip().replace(",", "")
    if not re.fullmatch(r"-?\d+(\.\d+)?", text):
        return None
    return float(text), len(text.partition(".")[2])


def _close(shown: tuple[float, int], real: float) -> bool:
    return abs(shown[0] - real) <= 0.5 * 10 ** -shown[1] + 1e-9


def same(shown: Any, real: Any) -> bool:
    """Is `shown` the value `real`, allowing for rounding?"""
    if shown is None or real is None or isinstance(shown, bool) or isinstance(real, bool):
        return shown == real or (shown in ("", "-", "–", "—") and real is None)
    a, b = _number(shown), _number(real)
    if a and b:
        return _close(a, b[0])
    x, y = str(shown).strip().casefold(), str(real).strip().casefold()
    # A date may be shown without its time.
    return x == y or (re.match(r"\d{4}-\d\d-\d\d", x) is not None and y.replace("t", " ").startswith(x.replace("t", " ")))


def _table_problems(table: dict[str, Any], found: list[Result]) -> list[str]:
    problems, places = [], []
    for c in table["columns"]:
        name = str(c.get("column") or "").casefold()
        at = [(r, [x.casefold() for x in r.columns].index(name)) for r in found
              if name in [x.casefold() for x in r.columns]]
        if not at:
            have = ", ".join(dict.fromkeys(x for r in found for x in r.columns)) or "none yet"
            problems.append(f'the column "{c["label"]}" is not in any query result ("column" must name one of: {have})')
        places.append(at)
    if problems:
        return problems
    used: list[set[int]] = [set() for _ in places]
    for n, row in enumerate(table["rows"], 1):
        if not isinstance(row, list) or len(row) != len(places):
            problems.append(f"row {n} must have {len(places)} values")
            continue
        # Result rows that hold each cell, then keep those tied to the row's other cells.
        hits = [[(id(r), k) for r, i in at for k, real in enumerate(r.rows) if same(v, real[i])]
                for v, at in zip(row, places)]
        missing = [j for j, h in enumerate(hits) if not h]
        if missing:
            problems += [f'row {n}: {row[j]!r} is not in the query result column "{table["columns"][j]["column"]}"'
                         for j in missing]
            continue
        anchor = set(hits[0])  # rows holding the first cell: the name or id the row is about
        for j, h in enumerate(hits):
            if not anchor & set(h):
                problems.append(f"row {n}: {row[j]!r} is in the results, but not next to {row[0]!r}")
            used[j] |= {r for r, _ in anchor & set(h)}
    for c, at, ids in zip(table["columns"], places, used):
        c["sources"] = next((r.sources[i] for r, i in at if id(r) in ids), at[0][0].sources[at[0][1]])
    return problems


def _selection_problems(selections: list[dict[str, Any]], found: list[Result]) -> list[str]:
    problems = []
    for s in selections:
        rows = [(r, row) for r in found for row in r.rows if any(same(s["id"], v) for v in row)]
        if not rows:
            problems.append(f"the id {s['id']!r} is not in any query result")
            continue
        # The id is real. Rows joined to a typed-in list of ids can now count for its values.
        rows += [(r, row) for r in found for row, typed in zip(r.rows, r.typed) if any(same(s["id"], v) for v in typed)]
        names = [v for _, row in rows for v in row if isinstance(v, str) and v.strip()]
        if s.get("label") and names and not any(v.casefold() in str(s["label"]).casefold() for v in names):
            problems.append(f"the label {s['label']!r} does not match any name next to id {s['id']} in the results")
        for key, value in (s.get("values") or {}).items():
            if not any(c.casefold() == str(key).casefold() and same(value, v)
                       for r, row in rows for c, v in zip(r.columns, row)):
                problems.append(f'{key} = {value!r} for id {s["id"]} is not in a query result '
                                "(name each value after its result column, and convert units in SQL)")
    return problems


def _figures(text: Any) -> list[tuple[float, int, str]]:
    out = []
    for m in _NUMBER.finditer(str(text or "")):
        n = _number(m.group())
        if n:
            out.append((*n, m.group()))
    return out


def answer_problems(answer: dict[str, Any], messages: list[dict[str, Any]], rule: dict[str, Any] | None,
                    unit_unknown: Callable[[str], bool] | None = None) -> list[str]:
    """What in the answer has no evidence. Empty = all backed. Adds `sources` to table columns."""
    found = results(messages)
    table, selections = answer.get("table"), answer.get("selections") or []
    problems = []
    if isinstance(table, dict) and table.get("columns"):
        problems += _table_problems(table, found)
        for c in table["columns"]:
            for source in c.get("sources", []) if unit_unknown and is_physical(c.get("unit")) else []:
                if unit_unknown(source):
                    problems.append(f'"{c["label"]}" is given in {c["unit"]}, but nothing states the unit of {source}: '
                                    f'call ask_user_clarification with field "{source}" first')
    problems += _selection_problems(selections, found)

    known = [float(len(selections)), float(len((table or {}).get("rows") or []))]
    known += [n for m in messages if m["role"] == "user" for n, *_ in _figures(m["content"])]
    known += [n for m in messages if m["role"] == "tool" and str(m["content"]).startswith("The user a")
              for n, *_ in _figures(m["content"])]
    known += [n for v in (rule or {}).values() for n, *_ in _figures(v)]
    known += [float(len(r.rows)) for r in found]
    for r in found:
        for v in (v for row in r.rows for v in row):
            number = _number(v)
            known += [number[0]] if number else [abs(n) for n, *_ in _figures(re.sub(r"[-T:/]", " ", str(v)))]
    texts = [("headline", answer.get("headline")), ("notes", answer.get("notes")),
             *((f"reason for {s['id']}", s.get("reason")) for s in selections)]
    for where, text in texts:
        for value, decimals, shown in _figures(text):
            if not any(_close((value, decimals), k) for k in known):
                problems.append(f"{shown} in the {where} is not in any query result")
    return problems
