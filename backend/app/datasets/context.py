"""What a run knows about its dataset: the discovered profile and the user's clarifications.

  discover()      read the structure through the MCP tools, flag ambiguous fields, and cache
                  the result until the structure changes (a fingerprint of tables, columns
                  and types, checked at the start of every run)
  DatasetContext  profile + clarifications, with the questions the rest of the app asks
  AskFirst        wraps the tools: a query that touches a flagged field the user hasn't
                  explained is refused, and the refusal tells the model what to ask. The
                  prompt asks for this too, but code is what guarantees it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Protocol

from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.agent.tools import ToolCallError
from app.datasets.ambiguity import (SAME_EVENT_SECONDS, converted_column, timestamp_candidates, timestamp_flag,
                                    unit_flags, unstated_flag, unstated_numbers)

PROFILE_VERSION = 2  # raise when the flag rules change, so cached profiles are rebuilt
MAX_PROFILED_TABLES = 60


class Tools(Protocol):
    async def call(self, name: str, arguments: dict[str, Any]) -> Any: ...


def table_identifier(name: str) -> sql.Identifier:
    """The MCP tools call tables `orders` (schema public) or `sales.orders`."""
    return sql.Identifier(*name.split(".", 1))


@dataclass
class DatasetContext:
    dataset: str
    tables: list[dict[str, Any]] = field(default_factory=list)
    flags: list[dict[str, Any]] = field(default_factory=list)
    meanings: dict[str, str] = field(default_factory=dict)  # clarified field -> the user's answer

    def flag_for(self, name: str) -> dict[str, Any] | None:
        """The flag a field name refers to: 'tracks.length', or either of two competing times."""
        name = name.strip().lower()
        for f in self.flags:
            if name == f["field"].lower() or name in {f"{f['table']}.{c}".lower() for c in f["columns"]}:
                return f
        return None

    def unanswered(self) -> list[dict[str, Any]]:
        return [f for f in self.flags if f["field"] not in self.meanings]

    def clarification(self, asked: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        """(the meaning if we already know it, the question to show). A flagged field gets our
        own wording and options, so the question always names the field."""
        name = str(asked.get("field") or "").strip()
        flag = self.flag_for(name)
        if not flag:  # the model may leave the table out, or word the question loosely
            matches = [(t, c) for t in self.tables for c in unstated_numbers(t)
                       if name.lower() in (c.lower(), f"{t['table']}.{c}".lower())]
            if len(matches) == 1:
                flag = self._unstated(*matches[0])
        key = flag["field"] if flag else name
        if flag:
            asked = {**asked, "field": key, "question": flag["question"], "options": flag["options"]}
        return self.meanings.get(key), asked

    def touched_unanswered(self, query: str) -> dict[str, Any] | None:
        """The first unexplained flagged field this SQL reads, if any."""
        text = re.sub(r"'(?:[^']|'')*'", "''", query)  # ignore words inside string values
        text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
        reads_all = re.search(r"(?:\bselect\s+(?:distinct\s+)?|,\s*|\.)\*", text, re.I)
        for f in self.unanswered():
            table = f["table"].rsplit(".", 1)[-1]
            if not re.search(rf"\b{re.escape(table)}\b", text, re.I):
                continue
            # `length(` is the Postgres function, not the column
            if reads_all or any(re.search(rf"\b{re.escape(c)}\b(?!\s*\()", text, re.I) for c in f["columns"]):
                return f
        for t in self.tables:  # any other number the query converts, whatever it is called
            name = t["table"]
            if re.search(rf"\b{re.escape(name.rsplit('.', 1)[-1])}\b", text, re.I):
                column = converted_column(text, [c for c in unstated_numbers(t) if f"{name}.{c}" not in self.meanings])
                if column:
                    return self._unstated(t, column)
        return None

    def _unstated(self, table: dict[str, Any], column: str) -> dict[str, Any]:
        samples = next((c.get("samples", []) for c in table["columns"] if c["name"] == column), [])
        return self.flag_for(f"{table['table']}.{column}") or unstated_flag(table["table"], column, samples)

    def unit_unknown(self, source: str) -> bool:
        """Is `table.column` a number whose unit neither the database nor the user has stated?"""
        table, _, column = source.rpartition(".")
        return any(t["table"].rsplit(".", 1)[-1] == table and column in unstated_numbers(t)
                   and f"{t['table']}.{column}" not in self.meanings for t in self.tables)


class AskFirst:
    def __init__(self, tools: Tools, context: DatasetContext):
        self._tools = tools
        self._context = context

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        if name == "run_query" and isinstance(arguments, dict):
            if arguments.get("dataset") != self._context.dataset:
                raise ToolCallError(f"this question is about the dataset '{self._context.dataset}'; query that one")
            flag = self._context.touched_unanswered(str(arguments.get("sql") or ""))
            if flag:
                raise ToolCallError(
                    f"not run: the meaning of {flag['field']} is not known ({flag['reason']}). If you need it, call "
                    f"ask_user_clarification with field \"{flag['field']}\". If you don't, leave it out of the "
                    "query (name your columns instead of using *).")
        return await self._tools.call(name, arguments)


# ---------------------------------------------------------------- discovery


def fingerprint(tables: list[dict[str, Any]]) -> str:
    shape = sorted((t["table"], c["name"], c["type"]) for t in tables for c in t["columns"])
    return hashlib.sha256(json.dumps([PROFILE_VERSION, shape]).encode()).hexdigest()


async def _same_event_columns(tools: Tools, dataset: str, table: dict[str, Any]) -> list[str]:
    """Time columns whose values are usually within an hour of each other."""
    close: list[str] = []
    for a, b in combinations(timestamp_candidates(table)[:5], 2):
        query = sql.SQL(
            "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(extract(epoch FROM (a - b)))) AS gap FROM "
            "(SELECT {a}::timestamp AS a, {b}::timestamp AS b FROM {t} "
            "WHERE {a} IS NOT NULL AND {b} IS NOT NULL LIMIT 5000) s"
        ).format(a=sql.Identifier(a), b=sql.Identifier(b), t=table_identifier(table["table"]))
        try:
            result = await tools.call("run_query", {"dataset": dataset, "sql": query.as_string(None)})
        except ToolCallError:  # too slow to compare, as a heavy view can be: ask the user
            close += [c for c in (a, b) if c not in close]
            continue
        gap = result["rows"][0][0] if result["rows"] else None
        if gap is not None and float(gap) <= SAME_EVENT_SECONDS:
            close += [c for c in (a, b) if c not in close]
    return close


async def build_profile(tools: Tools, dataset: str, listed: list[dict[str, Any]]) -> dict[str, Any]:
    tables, flags = [], []
    for t in listed[:MAX_PROFILED_TABLES]:
        table = await tools.call("describe_table", {"dataset": dataset, "table": t["table"]})
        tables.append(table)
        flags += unit_flags(table)
        close = await _same_event_columns(tools, dataset, table)
        if close:
            flags.append(timestamp_flag(table["table"], close))
    return {"tables": tables, "flags": flags, "tables_not_profiled": max(0, len(listed) - MAX_PROFILED_TABLES)}


async def load_context(pool: AsyncConnectionPool, tools: Tools, dataset: str, *, rebuild: bool = False) -> DatasetContext:
    listed = await tools.call("list_tables", {"dataset": dataset})
    print_ = fingerprint(listed)
    async with pool.connection() as conn:
        cached = await (await conn.execute(
            "SELECT fingerprint, profile FROM dataset_profiles WHERE dataset = %s", (dataset,))).fetchone()
    if cached and cached["fingerprint"] == print_ and not rebuild:
        profile = cached["profile"]
    else:
        profile = await build_profile(tools, dataset, listed)
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO dataset_profiles (dataset, fingerprint, profile) VALUES (%s, %s, %s) "
                "ON CONFLICT (dataset) DO UPDATE SET fingerprint = EXCLUDED.fingerprint, "
                "profile = EXCLUDED.profile, built_at = now()", (dataset, print_, Jsonb(profile)))
    return DatasetContext(dataset, profile["tables"], profile["flags"], await load_meanings(pool, dataset))


async def load_meanings(pool: AsyncConnectionPool, dataset: str) -> dict[str, str]:
    async with pool.connection() as conn:
        rows = await (await conn.execute(
            "SELECT field, meaning FROM clarifications WHERE dataset = %s ORDER BY field", (dataset,))).fetchall()
    return {r["field"]: r["meaning"] for r in rows}


async def sync_datasets(pool: AsyncConnectionPool, tools: Tools) -> list[str]:
    """Register every dataset the MCP server can read, so an attached one is usable at once."""
    names = [d["name"] for d in await tools.call("list_datasets", {})]
    async with pool.connection() as conn:
        for name in names:
            await conn.execute("INSERT INTO datasets (name, title) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
                               (name, name.replace("_", " ").capitalize()))
    return names
