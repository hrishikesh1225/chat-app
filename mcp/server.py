"""boom-data: a read-only MCP server over the Postgres dataset databases.

Four tools: list_datasets, list_tables, describe_table, run_query.

Every connection logs in as the `reader` role (SELECT only, read-only sessions, with a
time limit) and is reused through a small pool per dataset (pools.py). Each tool also opens
its own READ ONLY transaction. The server never holds the app database's credentials or
the superuser's.

Datasets can be large, and their structure is read before every question, so list_tables and
describe_table never read a whole large table: counts are Postgres's own estimate and
samples come from the first rows. Anything still too slow is left out, not an error.

Transport: MCP "streamable HTTP" at http://mcp:8001/mcp, stateless, JSON responses.
"""

from __future__ import annotations

import datetime as dt
import decimal
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from psycopg import sql
from psycopg_pool import PoolTimeout

from columns import trace
from pools import Pools
from sqlguard import GuardError, check_select

READER_DSN_TEMPLATE = os.environ.get(
    "READER_DSN_TEMPLATE", "postgresql://reader:reader@localhost:5432/{db}"
)
DATASET_PREFIX = "ds_"
MAX_ROWS = 200
QUERY_TIMEOUT = float(os.environ.get("QUERY_TIMEOUT_SECONDS") or 5)
SAMPLE_VALUES = 5
SAMPLE_ROWS = 10_000  # samples come from this many rows, not the whole table
EXACT_COUNT_ROWS = 100_000  # larger tables get an estimated row count
DETAIL_TIMEOUT = 0.5  # seconds for one count or sample
DETAIL_BUDGET = 3.0  # seconds for all of them in one tool call
SAMPLE_MAX_CHARS = 80

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

pools = Pools(READER_DSN_TEMPLATE, size=int(os.environ.get("DB_POOL_SIZE") or 8))

mcp = MCPServer(
    "boom-data",
    instructions=(
        "Read-only access to PostgreSQL 16 datasets. Start with list_datasets, then "
        "list_tables and describe_table to learn the schema, then run_query with one SELECT "
        "in PostgreSQL syntax."
    ),
)


# ---------------------------------------------------------------- helpers

@asynccontextmanager
async def _read_only(database: str) -> AsyncIterator[psycopg.AsyncConnection]:
    """A pooled reader connection with one READ ONLY transaction and a statement timeout."""
    pool = await pools.get(database)
    try:
        conn = await pool.getconn()
    except PoolTimeout:
        # The driver's message includes host names and user names; never pass it on.
        raise ToolError(f"could not get a connection to the dataset database '{database}'; "
                        "it is unreachable or very busy") from None
    try:
        async with conn.transaction():
            await _limit(conn, QUERY_TIMEOUT)
            yield conn
    finally:
        await pool.putconn(conn)


async def _limit(conn: psycopg.AsyncConnection, seconds: float) -> None:
    await conn.execute(f"SET LOCAL statement_timeout = {max(1, round(seconds * 1000))}")


class _Details:
    """Runs the small extra queries (counts, samples) of one tool call. One that is slow or
    fails gives None, and once the budget is spent the rest are skipped."""

    def __init__(self, conn: psycopg.AsyncConnection):
        self.conn = conn
        self.ends = time.monotonic() + DETAIL_BUDGET

    async def rows(self, query: sql.Composable) -> list[tuple] | None:
        left = self.ends - time.monotonic()
        if left <= 0:
            return None
        try:
            async with self.conn.transaction():  # a savepoint: a failure doesn't end the tool's transaction
                await _limit(self.conn, min(DETAIL_TIMEOUT, left))
                rows = await (await self.conn.execute(query)).fetchall()
                await _limit(self.conn, QUERY_TIMEOUT)
                return rows
        except psycopg.OperationalError as e:
            if isinstance(e, psycopg.errors.QueryCanceled):
                return None
            raise
        except psycopg.Error:
            return None


def _pg_error(e: psycopg.Error) -> ToolError:
    """Turn a Postgres error into a tool error with only the server's own message."""
    diag = getattr(e, "diag", None)
    primary = getattr(diag, "message_primary", None) or type(e).__name__
    hint = getattr(diag, "message_hint", None)
    if isinstance(e, psycopg.errors.QueryCanceled):
        primary = f"query cancelled after {QUERY_TIMEOUT:g}s (statement timeout); simplify it or add filters"
    return ToolError(f"{primary}" + (f" (hint: {hint})" if hint else ""))


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return f"{v.total_seconds()} seconds"
    if isinstance(v, (uuid.UUID, bytes, memoryview)):
        return str(v) if not isinstance(v, (bytes, memoryview)) else f"<{len(bytes(v))} bytes>"
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return str(v)


async def _dataset_names() -> dict[str, str]:
    """{dataset name: database name} for every ds_* database that reader may connect to."""
    async with _read_only("postgres") as conn:
        cur = await conn.execute(
            """
            SELECT datname FROM pg_database
            WHERE datname LIKE 'ds\\_%' AND NOT datistemplate
              AND has_database_privilege(datname, 'CONNECT')
            ORDER BY datname
            """
        )
        rows = await cur.fetchall()
    return {r[0][len(DATASET_PREFIX):]: r[0] for r in rows}


async def _database_for(dataset: str) -> str:
    names = await _dataset_names()
    if dataset not in names:
        known = ", ".join(sorted(names)) or "none"
        raise ToolError(f"unknown dataset '{dataset}'; available: {known}")
    return names[dataset]


_TABLES_SQL = """
SELECT c.table_schema, c.table_name, c.column_name, c.data_type, c.is_nullable,
       col_description(format('%I.%I', c.table_schema, c.table_name)::regclass, c.ordinal_position) AS comment
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
  AND t.table_type IN ('BASE TABLE', 'VIEW')
  -- partitions are storage for their parent table, which already shows every row
  AND NOT (SELECT relispartition FROM pg_class
           WHERE oid = format('%I.%I', c.table_schema, c.table_name)::regclass)
  AND has_table_privilege(quote_ident(c.table_schema) || '.' || quote_ident(c.table_name), 'SELECT')
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""


def _display_name(schema: str, table: str) -> str:
    return table if schema == "public" else f"{schema}.{table}"


async def _tables(conn: psycopg.AsyncConnection) -> dict[str, dict[str, Any]]:
    cur = await conn.execute(_TABLES_SQL)
    tables: dict[str, dict[str, Any]] = {}
    for schema, table, column, dtype, nullable, comment in await cur.fetchall():
        t = tables.setdefault(
            _display_name(schema, table), {"schema": schema, "table": table, "columns": []}
        )
        t["columns"].append({"name": column, "type": dtype, "nullable": nullable == "YES",
                             **({"comment": comment} if comment else {})})
    return tables


async def _schema(conn: psycopg.AsyncConnection) -> dict[str, dict[str, dict[str, str]]]:
    """Every readable column, partitions included: {schema: {table: {column: type}}}."""
    cur = await conn.execute("""
        SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns
        WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
        ORDER BY table_schema, table_name, ordinal_position""")
    out: dict[str, dict[str, dict[str, str]]] = {}
    for schema, table, column, dtype in await cur.fetchall():
        out.setdefault(schema, {}).setdefault(table, {})[column] = dtype
    return out


async def _estimates(conn: psycopg.AsyncConnection) -> dict[tuple[str, str], int]:
    """Rows per table as of its last ANALYZE, which attaching runs. Missing for views."""
    cur = await conn.execute("""
        SELECT n.nspname, c.relname, c.reltuples::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'm') AND c.reltuples >= 0""")
    return {(schema, table): n for schema, table, n in await cur.fetchall()}


async def _row_count(details: _Details, estimates: dict[tuple[str, str], int], schema: str, table: str) -> dict[str, Any]:
    """Exact for small tables; "about" for large ones, to 3 figures; None if it can't be told quickly."""
    estimate = estimates.get((schema, table))
    if estimate is None or estimate <= EXACT_COUNT_ROWS:
        rows = await details.rows(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table)))
        if rows:
            return {"row_count": rows[0][0], "row_count_exact": True}
    return {"row_count": int(float(f"{estimate:.3g}")) if estimate else None, "row_count_exact": False}


async def _samples(details: _Details, table: sql.Identifier, column: sql.Identifier) -> list[Any]:
    first_rows = sql.SQL("(SELECT {c} FROM {t} LIMIT {n}) AS first_rows WHERE {c} IS NOT NULL LIMIT {k}").format(
        c=column, t=table, n=sql.Literal(SAMPLE_ROWS), k=sql.Literal(SAMPLE_VALUES))
    for select in ("SELECT DISTINCT {} FROM ", "SELECT {} FROM "):  # some types, such as json, have no DISTINCT
        rows = await details.rows(sql.SQL(select).format(column) + first_rows)
        if rows is not None:
            return [r[0] for r in rows]
    return []


_FOREIGN_KEYS_SQL = """
SELECT a.attname, fn.nspname, fc.relname, fa.attname
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_class fc ON fc.oid = con.confrelid
JOIN pg_namespace fn ON fn.oid = fc.relnamespace
CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(src, dst)
JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.src
JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = k.dst
WHERE con.contype = 'f' AND n.nspname = %s AND c.relname = %s
ORDER BY a.attnum
"""


# ---------------------------------------------------------------- tools

@mcp.tool(annotations=READ_ONLY)
async def list_datasets() -> list[dict[str, str]]:
    """List the datasets you can query. Each dataset is a separate PostgreSQL database."""
    return [{"name": name, "database": db} for name, db in (await _dataset_names()).items()]


@mcp.tool(annotations=READ_ONLY)
async def list_tables(dataset: str) -> list[dict[str, Any]]:
    """List a dataset's tables with their row counts, column names and column types.

    A row count is an estimate when row_count_exact is false: use run_query to count exactly.
    Use describe_table next for sample values and foreign keys before writing a query.
    """
    database = await _database_for(dataset)
    try:
        async with _read_only(database) as conn:
            tables = await _tables(conn)
            estimates, details = await _estimates(conn), _Details(conn)
            out = []
            for name, t in tables.items():
                out.append(
                    {
                        "table": name,
                        **await _row_count(details, estimates, t["schema"], t["table"]),
                        "columns": [{"name": c["name"], "type": c["type"]} for c in t["columns"]],
                    }
                )
            return out
    except psycopg.Error as e:
        raise _pg_error(e) from None


@mcp.tool(annotations=READ_ONLY)
async def describe_table(dataset: str, table: str) -> dict[str, Any]:
    """Describe one table: each column's type, whether it can be null, and up to 5 distinct
    sample values, plus the table's foreign keys and row count (an estimate when row_count_exact is
    false). Samples come from the first rows, so they don't show every value.

    Samples help interpret a column, for example whether a number is seconds or milliseconds.
    Units are not stored in the database: if a column's meaning or unit is unclear, say so.
    """
    database = await _database_for(dataset)
    try:
        async with _read_only(database) as conn:
            tables = await _tables(conn)
            if table not in tables:
                known = ", ".join(sorted(tables)) or "none"
                raise ToolError(f"unknown table '{table}' in dataset '{dataset}'; tables: {known}")
            t = tables[table]
            ident = sql.Identifier(t["schema"], t["table"])
            details = _Details(conn)
            count = await _row_count(details, await _estimates(conn), t["schema"], t["table"])
            columns = []
            for c in t["columns"]:
                samples = []
                for v in await _samples(details, ident, sql.Identifier(c["name"])):
                    v = _jsonable(v)
                    if isinstance(v, str) and len(v) > SAMPLE_MAX_CHARS:
                        v = v[:SAMPLE_MAX_CHARS] + "…"
                    samples.append(v)
                columns.append({**c, "samples": samples})
            cur = await conn.execute(_FOREIGN_KEYS_SQL, (t["schema"], t["table"]))
            fks = [
                {"column": col, "references": f"{_display_name(fs, ft)}.{fcol}"}
                for col, fs, ft, fcol in await cur.fetchall()
            ]
            return {
                "table": table,
                **count,
                "columns": columns,
                "foreign_keys": fks,
            }
    except psycopg.Error as e:
        raise _pg_error(e) from None


async def execute_query(dataset: str, query: str, *, guard: bool = True) -> dict[str, Any]:
    """The body of run_query. `guard=False` exists only so tests can prove that the
    database refuses writes on its own."""
    if guard:
        try:
            check_select(query)
        except GuardError as e:
            raise ToolError(str(e)) from None
    database = await _database_for(dataset)
    started = time.perf_counter()
    try:
        async with _read_only(database) as conn:
            sources = trace(query, await _schema(conn)) if guard else []
            cur = await conn.execute(query)
            if cur.description is None:
                raise ToolError("the statement returned no rows to read")
            columns = [d.name for d in cur.description]
            rows = await cur.fetchmany(MAX_ROWS + 1)
    except GuardError as e:
        raise ToolError(str(e)) from None
    except psycopg.Error as e:
        raise _pg_error(e) from None
    if guard and len(sources) != len(columns):
        raise ToolError("could not trace this query's columns; name each column instead of using *")
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    return {
        "columns": columns,
        "sources": sources,
        "rows": [[_jsonable(v) for v in r] for r in rows],
        "row_count": len(rows),
        "truncated": truncated,
        "ms": round((time.perf_counter() - started) * 1000),
    }


@mcp.tool(annotations=READ_ONLY)
async def run_query(dataset: str, sql: str) -> dict[str, Any]:
    """Run ONE read-only SELECT (PostgreSQL 16 syntax) against a dataset.

    Returns column names, the real columns each one comes from (`sources`; empty means you typed
    the value in, so it is not data), and at most 200 rows; `truncated` is true if there were more,
    so aggregate or filter in SQL instead of reading raw rows. Writes, multiple statements
    and settings changes are rejected. Slow queries are cancelled (after 5 seconds by default).
    """
    return await execute_query(dataset, sql)


# ---------------------------------------------------------------- entry point

def _transport_security() -> TransportSecuritySettings:
    # DNS-rebinding protection checks the Host header. Allow the Compose service name
    # and local access; the port is not published outside Docker's network.
    hosts = os.environ.get("MCP_ALLOWED_HOSTS", "mcp:8001,localhost:8001,127.0.0.1:8001")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[h.strip() for h in hosts.split(",") if h.strip()],
        allowed_origins=[],
    )


async def main() -> None:
    try:
        await mcp.run_streamable_http_async(
            host="0.0.0.0",
            port=int(os.environ.get("MCP_PORT", "8001")),
            stateless_http=True,
            json_response=True,
            transport_security=_transport_security(),
        )
    finally:
        await pools.close()


if __name__ == "__main__":
    import anyio

    anyio.run(main)
