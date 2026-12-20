"""Datasets: what is attached, what was discovered, and what the user has explained.

  GET  /api/datasets                  registers any newly attached dataset, then lists them all
  GET  /api/datasets/{name}           tables, fields, types, unclear fields, clarifications
  POST /api/datasets/{name}/refresh   the same, after reading the structure again
  DELETE /api/datasets/{name}/clarifications?field=...   forget an answer, so it is asked again
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.agent.tools import ToolCallError, ToolsUnavailable
from app.datasets.context import load_context, sync_datasets

router = APIRouter(prefix="/api")

_UNAVAILABLE = ("The database tools can't be reached, so this list may be out of date. "
                "Check that the mcp container is running.")


@router.get("/datasets")
async def list_datasets(request: Request) -> dict[str, Any]:
    ctx = request.app.state.ctx
    readable, warning = None, None
    try:
        async with ctx.open_tools() as tools:
            readable = await sync_datasets(ctx.pool, tools)
    except (ToolsUnavailable, ToolCallError):
        warning = _UNAVAILABLE
    async with ctx.pool.connection() as conn:
        rows = await (await conn.execute("SELECT name, title, attached_at FROM datasets ORDER BY attached_at, name")).fetchall()
    return jsonable_encoder({"datasets": [r for r in rows if readable is None or r["name"] in readable],
                             "warning": warning})


async def _profile(name: str, request: Request, *, rebuild: bool) -> JSONResponse:
    ctx = request.app.state.ctx
    try:
        async with ctx.open_tools() as tools:
            if name not in await sync_datasets(ctx.pool, tools):
                return JSONResponse({"error": "unknown_dataset", "message": f"No dataset called {name!r}."}, 404)
            context = await load_context(ctx.pool, tools, name, rebuild=rebuild)
    except (ToolsUnavailable, ToolCallError) as e:
        return JSONResponse({"error": "tools_unavailable", "message": ctx.redact(f"The dataset could not be read: {e}")}, 503)
    return JSONResponse(jsonable_encoder({
        "name": name, "tables": context.tables,
        "unclear_fields": [{**f, "meaning": context.meanings.get(f["field"])} for f in context.flags]
        # answered questions about other fields, so those answers can be undone too
        + [{"field": f, "meaning": m} for f, m in context.meanings.items() if not context.flag_for(f)],
        "clarifications": context.meanings,
    }))


@router.get("/datasets/{name}")
async def get_dataset(name: str, request: Request) -> JSONResponse:
    return await _profile(name, request, rebuild=False)


@router.post("/datasets/{name}/refresh")
async def refresh_dataset(name: str, request: Request) -> JSONResponse:
    return await _profile(name, request, rebuild=True)


@router.delete("/datasets/{name}/clarifications")
async def forget_clarification(name: str, request: Request, field: str = Query(min_length=1, max_length=300)) -> JSONResponse:
    """Undo a wrong answer. Finished runs keep the meaning they were checked with."""
    async with request.app.state.ctx.pool.connection() as conn:
        gone = await conn.execute("DELETE FROM clarifications WHERE dataset = %s AND field = %s", (name, field))
    if gone.rowcount == 0:
        return JSONResponse({"error": "not_found", "message": f"No answer is stored for {field!r}."}, 404)
    return JSONResponse({"dataset": name, "field": field, "forgotten": True})
