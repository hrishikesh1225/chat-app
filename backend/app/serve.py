"""Starts the backend: `python -m app.serve` (the Dockerfile's command).

Why not plain `uvicorn`: on a stop signal it first waits for open connections to close, and
only then tells the app. A live trace stays open while its run works, so the run kept calling
the model during that wait: 5 more calls in about 3 seconds, for a run that then failed.
Server.shutdown() is the first thing uvicorn does after the signal, so runs are ended there.

uvicorn doesn't document shutdown(), so its version is pinned in pyproject.toml, and
tests/test_stop.py fails if an upgrade changes it.
"""

from __future__ import annotations

import logging
import socket

import uvicorn
from fastapi import FastAPI

log = logging.getLogger("uvicorn.error")
CLOSE_SECONDS = 3  # for connections that don't close by themselves


class Server(uvicorn.Server):
    def __init__(self, app: FastAPI, *, host: str = "0.0.0.0", port: int = 8000):
        super().__init__(uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=CLOSE_SECONDS))
        self.app = app

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        try:
            await self.app.state.ctx.executor.stop()
        except Exception:  # never block the stop: recover() settles the runs at the next start
            log.exception("could not settle the runs before stopping")
        await super().shutdown(sockets)


if __name__ == "__main__":
    from app.main import app

    Server(app).run()
