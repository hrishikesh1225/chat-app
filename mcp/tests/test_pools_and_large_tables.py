"""Connections are reused safely, and reading a dataset's structure never waits on a large table."""

import asyncio
import time

import pytest
from psycopg import sql
from test_readonly import pytestmark, run  # noqa: F401  (pytestmark skips these without a database)

import server


async def _returned():
    """A connection is cleared in the background, just after it is handed back."""
    await asyncio.sleep(0.1)


async def _pid():
    async with server._read_only("ds_music") as conn:
        pid = (await (await conn.execute("SELECT pg_backend_pid()")).fetchone())[0]
    await _returned()
    return pid


def test_a_connection_is_reused():
    async def go():
        return {await _pid() for _ in range(5)}
    assert len(run(go)) == 1


def test_more_queries_than_connections_wait_their_turn():
    async def go():
        server.pools.size = 2
        pids = set()

        async def one():
            async with server._read_only("ds_music") as conn:
                await conn.execute("SELECT pg_sleep(0.05)")
                pids.add((await (await conn.execute("SELECT pg_backend_pid()")).fetchone())[0])
        await asyncio.gather(*(one() for _ in range(10)))
        return pids
    assert len(run(go)) == 2


def test_nothing_carries_over_to_the_next_query():
    """Even if a query got past the guard and switched the protections off."""
    async def go():
        before = await _pid()
        await server.execute_query("music", "SELECT set_config('default_transaction_read_only', 'off', false), "
                                            "set_config('statement_timeout', '0', false), pg_advisory_lock(7)", guard=False)
        await _returned()
        async with server._read_only("ds_music") as conn:
            row = await (await conn.execute(
                "SELECT pg_backend_pid(), current_setting('default_transaction_read_only'), "
                "current_setting('statement_timeout'), current_setting('transaction_read_only'), "
                "(SELECT count(*) FROM pg_locks WHERE locktype = 'advisory')")).fetchone()
        return before, row
    before, (pid, *rest) = run(go)
    assert pid == before and rest == ["on", "5s", "on", 0]


def test_a_failed_query_leaves_the_connection_usable():
    async def go():
        with pytest.raises(server.ToolError):
            await server.execute_query("music", "SELECT 1/0 AS x FROM plays")
        return await server.execute_query("music", "SELECT count(*) AS n FROM plays")
    assert run(go)["rows"][0][0] > 0


def test_a_small_table_is_counted_and_a_large_one_estimated():
    async def go():
        async with server._read_only("ds_music") as conn:
            details = server._Details(conn)
            return [await server._row_count(details, {("public", "plays"): n}, "public", "plays") for n in (10, 59_995_328)]
    small, large = run(go)
    assert small["row_count"] >= 6005 and small["row_count_exact"] is True
    assert large == {"row_count": 60_000_000, "row_count_exact": False}


def test_a_slow_detail_is_left_out_and_the_rest_still_works(monkeypatch):
    monkeypatch.setattr(server, "DETAIL_TIMEOUT", 0.05)

    async def go():
        async with server._read_only("ds_music") as conn:
            details = server._Details(conn)
            slow = await details.rows(sql.SQL("SELECT pg_sleep(3)"))
            after = await details.rows(sql.SQL("SELECT 1"))
            limit = (await (await conn.execute("SHOW statement_timeout")).fetchone())[0]
            details.ends = 0
            return slow, after, limit, await details.rows(sql.SQL("SELECT 1"))
    started = time.monotonic()
    assert run(go) == (None, [(1,)], "5s", None)
    assert time.monotonic() - started < 1


def test_types_that_cannot_be_compared_still_get_samples():
    async def go():
        async with server._read_only("ds_music") as conn:  # pg_node_tree, like json, has no DISTINCT
            return await server._samples(server._Details(conn), sql.Identifier("pg_catalog", "pg_rewrite"), sql.Identifier("ev_action"))
    assert len(run(go)) == 5
