# MCP tools contract (server `boom-data`, streamable HTTP at `http://mcp:8001/mcp`)

All tools are annotated `readOnlyHint: true` (`read_only_hint` in the Python SDK 2.x). Enforcement is in the database role and the transaction, not in the annotation.

| Tool | Input | Output |
|---|---|---|
| `list_datasets` | – | `[{name, database}]` for databases named `ds_*` that `reader` can connect to |
| `list_tables` | `{dataset}` | `[{table, row_count, row_count_exact, columns:[{name, type}]}]` (exact up to about 100,000 rows; above that Postgres's estimate, with `row_count_exact: false`; null if it can't be told quickly) |
| `describe_table` | `{dataset, table}` | `{table, row_count, row_count_exact, columns:[{name, type, nullable, samples:[≤5 distinct non-null, from the first 10,000 rows]}], foreign_keys:[{column, references}]}` (foreign keys read from `pg_constraint`, because `information_schema` hides constraints from roles that don't own the table) |
| `run_query` | `{dataset, sql}` (PostgreSQL 16 dialect) | `{columns:[...], rows:[[...]], row_count, truncated: bool, ms}` |

**`run_query` rules:**
- sqlglot parses `sql`; exactly one statement, a SELECT, UNION of SELECTs, or WITH … SELECT. Otherwise the tool error `only a single read-only SELECT is allowed`.
- Runs as role `reader` inside `BEGIN READ ONLY; SET LOCAL statement_timeout` (`QUERY_TIMEOUT_SECONDS`, default 5), on a pooled connection that is cleared with `DISCARD ALL` after each use. At most 200 rows are returned, with `truncated: true` beyond that.
- The guard also rejects `SELECT … INTO`, `FOR UPDATE`, and functions that change settings or touch the server: `set_config` (which could switch off the timeout), `pg_sleep`, file readers, `nextval` and others (see `mcp/sqlguard.py`).
- Errors (syntax, timeout, permission) come back as tool errors with the Postgres message. Connection strings are never included; connection failures return a generic message.
