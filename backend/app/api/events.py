"""The live trace: GET /api/runs/{id}/events, as server-sent events (SSE).

Every event is read from run_events, so a live view and a replay from history are the same
thing. Each message carries the event's number as its SSE id. After a dropped connection the
browser (or the CLI) sends back the last one it saw in Last-Event-ID, and gets the rest.

The stream closes with an `end` message once the run has finished or paused for a
clarification. The status is read before the events, and the two are written together, so
the last event is never missed.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import AsyncIterator

from fastapi import APIRouter, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse

router = APIRouter(prefix="/api")

POLL_SECONDS = 0.1
KEEPALIVE_SECONDS = 15
SETTLED = {"succeeded", "succeeded_rule_failed", "failed", "needs_clarification"}


def _message(event: str, data: object, id_: int | None = None) -> str:
    head = f"id: {id_}\n" if id_ is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"


@router.get("/runs/{run_id}/events", response_model=None)
async def stream_events(run_id: uuid.UUID, request: Request, after: int = Query(0, ge=0),
                        last_event_id: str | None = Header(default=None)) -> StreamingResponse | JSONResponse:
    ctx = request.app.state.ctx
    pool = ctx.pool
    async with pool.connection() as conn:
        if not await (await conn.execute("SELECT 1 FROM runs WHERE id = %s", (run_id,))).fetchone():
            return JSONResponse({"error": "run_not_found", "message": f"No run with id {run_id}."}, status_code=404)
    if last_event_id and last_event_id.isdigit():
        after = max(after, int(last_event_id))

    async def stream() -> AsyncIterator[str]:
        seen, quiet = after, 0.0
        while True:
            # Read before the run, so a run settled by the stop is still delivered below.
            closing = ctx.executor.stopped
            async with pool.connection() as conn:
                status = (await (await conn.execute("SELECT status FROM runs WHERE id = %s", (run_id,))).fetchone())["status"]
                events = await (await conn.execute(
                    "SELECT seq, type, payload, created_at FROM run_events WHERE run_id = %s AND seq > %s ORDER BY seq",
                    (run_id, seen))).fetchall()
            for e in events:
                seen = e["seq"]
                yield _message(e["type"], e, seen)
            if status in SETTLED:
                yield _message("end", {"status": status})
                return
            if closing:
                return  # no `end`: the client reconnects, and continues after the restart
            quiet = 0.0 if events else quiet + POLL_SECONDS
            if quiet >= KEEPALIVE_SECONDS:
                quiet = 0.0
                yield ": still running\n\n"
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
