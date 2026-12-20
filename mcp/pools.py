"""Reader connections, reused instead of opened for every query.

Postgres connects to one database at a time, so there is one pool per dataset. A pool starts
empty, grows to POOL_SIZE while queries overlap, and closes a connection after a minute unused,
so a dataset nobody is asking about holds nothing open. When all are busy, callers wait in line;
that also caps what many users at once can ask of Postgres (100 connections by default).

A reused connection must not carry anything over from the last query: each one is cleared with
DISCARD ALL before it goes back, and checked before it is handed out, so a database restart
isn't noticed.
"""

from __future__ import annotations

import asyncio

import psycopg
from psycopg_pool import AsyncConnectionPool

IDLE_SECONDS = 60.0
WAIT_SECONDS = 10.0  # for a free connection


async def _configure(conn: psycopg.AsyncConnection) -> None:
    await conn.set_autocommit(True)  # so DISCARD ALL can run; every query still opens a transaction
    await conn.set_read_only(True)  # psycopg then starts transactions with BEGIN READ ONLY
    conn.prepare_threshold = None  # DISCARD ALL drops prepared statements, so never rely on them


async def _clear(conn: psycopg.AsyncConnection) -> None:
    await conn.execute("DISCARD ALL")


class Pools:
    def __init__(self, dsn_template: str, size: int):
        self.dsn_template = dsn_template
        self.size = size
        self._pools: dict[str, AsyncConnectionPool] = {}
        self._lock = asyncio.Lock()

    async def get(self, database: str) -> AsyncConnectionPool:
        async with self._lock:
            pool = self._pools.get(database)
            if pool is None:
                pool = AsyncConnectionPool(
                    self.dsn_template.format(db=database), name=database, min_size=0, max_size=self.size,
                    max_idle=IDLE_SECONDS, timeout=WAIT_SECONDS, reconnect_timeout=WAIT_SECONDS, open=False,
                    configure=_configure, reset=_clear, check=AsyncConnectionPool.check_connection,
                    kwargs={"connect_timeout": 5})
                await pool.open()
                self._pools[database] = pool
            return pool

    async def close(self) -> None:
        async with self._lock:
            for pool in self._pools.values():
                await pool.close()
            self._pools.clear()
