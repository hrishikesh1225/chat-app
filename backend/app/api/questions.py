"""Saved questions: POST and GET /api/questions. Running one is in api/runs.py."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.rules.spec import check_rule_spec

router = APIRouter(prefix="/api")


class QuestionRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    dataset: str = Field(min_length=1, max_length=100)
    rule: dict[str, Any] | None = None

    _rule = field_validator("rule")(check_rule_spec)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("the question is empty")
        return text.strip()


@router.post("/questions")
async def save_question(body: QuestionRequest, request: Request) -> JSONResponse:
    async with request.app.state.ctx.pool.connection() as conn:
        if not await (await conn.execute("SELECT 1 FROM datasets WHERE name = %s", (body.dataset,))).fetchone():
            return JSONResponse({"error": "unknown_dataset", "message": f"No dataset called {body.dataset!r}."}, 422)
        row = await (await conn.execute(
            "INSERT INTO saved_questions (text, dataset, rule) VALUES (%s, %s, %s) RETURNING *",
            (body.text, body.dataset, Jsonb(body.rule) if body.rule else None))).fetchone()
    return JSONResponse(jsonable_encoder({**row, "runs": 0, "last_run": None}), status_code=201)


@router.get("/questions")
async def list_questions(request: Request) -> dict[str, Any]:
    async with request.app.state.ctx.pool.connection() as conn:
        rows = await (await conn.execute(
            """SELECT q.*, (SELECT count(*) FROM runs r WHERE r.saved_question_id = q.id) AS runs,
                      (SELECT jsonb_build_object('id', r.id, 'status', r.status, 'created_at', r.created_at)
                         FROM runs r WHERE r.saved_question_id = q.id ORDER BY r.created_at DESC LIMIT 1) AS last_run
                 FROM saved_questions q ORDER BY q.id""")).fetchall()
    return jsonable_encoder({"questions": rows})
