"""The user's agent library: custom commands (MCP prompts) and knowledge notes (MCP resources). Agents may read; only the
signed-in person writes."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.accounts.deps import current_user, get_factory, is_bearer
from backend.core.db import request_session
from backend.schemas.interfaces import UserCtx

lib = APIRouter(tags=["agent"])
MAX_COMMANDS, MAX_KNOWLEDGE = 30, 100


def person(request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> UserCtx:
    if is_bearer(request):
        raise HTTPException(403, "token_not_allowed")  # an agent must not edit its own commands or knowledge
    return user


class CommandIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    description: str = Field(default="", max_length=200)
    template: str = Field(min_length=1, max_length=8000)


class KnowledgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=50000)


@lib.get("/agent/commands")
def list_commands(request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> dict:
    with request_session(get_factory(request), user.id) as s:
        rows = s.execute(text("SELECT id, name, description, template FROM agent_command WHERE owner_id = :u ORDER BY name"), {"u": user.id}).all()
    return {"commands": [{"id": str(r.id), "name": r.name, "description": r.description, "template": r.template} for r in rows]}


@lib.put("/agent/commands")
def save_command(body: CommandIn, request: Request, user: Annotated[UserCtx, Depends(person)]) -> dict:
    with request_session(get_factory(request), user.id) as s:
        n = s.execute(text("SELECT count(*) FROM agent_command WHERE owner_id = :u AND name <> :n"), {"u": user.id, "n": body.name}).scalar_one()
        if n >= MAX_COMMANDS:
            raise HTTPException(409, "command_limit")
        cid = s.execute(
            text(
                "INSERT INTO agent_command (owner_id, name, description, template) VALUES (:u, :n, :d, :t) "
                "ON CONFLICT (owner_id, name) DO UPDATE SET description = :d, template = :t, updated_at = now() RETURNING id"
            ),
            {"u": user.id, "n": body.name, "d": body.description, "t": body.template},
        ).scalar_one()
    return {"id": str(cid)}


@lib.delete("/agent/commands/{cid}", status_code=204)
def delete_command(cid: uuid.UUID, request: Request, user: Annotated[UserCtx, Depends(person)]) -> Response:
    with request_session(get_factory(request), user.id) as s:
        if not s.execute(text("DELETE FROM agent_command WHERE id = :i AND owner_id = :u"), {"i": cid, "u": user.id}).rowcount:
            raise HTTPException(404, "not_found")
    return Response(status_code=204)


@lib.get("/agent/knowledge")
def list_knowledge(request: Request, user: Annotated[UserCtx, Depends(current_user)], q: str = "") -> dict:
    """Titles and sizes; with q, the notes whose title or text contains it, each with a short excerpt."""
    q = q.strip()[:100]
    with request_session(get_factory(request), user.id) as s:
        rows = s.execute(
            text(
                "SELECT id, title, length(body) AS size, "
                "CASE WHEN :q = '' THEN NULL ELSE substr(body, greatest(1, position(lower(:q) in lower(body)) - 80), 240) END AS excerpt "
                "FROM agent_knowledge WHERE owner_id = :u AND (:q = '' OR title ILIKE '%' || :ql || '%' OR body ILIKE '%' || :ql || '%') "
                "ORDER BY created_at DESC LIMIT 100"
            ),
            {"u": user.id, "q": q, "ql": q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")},
        ).all()
    return {"notes": [{"id": str(r.id), "title": r.title, "size": r.size, **({"excerpt": r.excerpt} if r.excerpt else {})} for r in rows]}


@lib.get("/agent/knowledge/{kid}")
def read_knowledge(kid: uuid.UUID, request: Request, user: Annotated[UserCtx, Depends(current_user)]) -> dict:
    with request_session(get_factory(request), user.id) as s:
        r = s.execute(text("SELECT id, title, body FROM agent_knowledge WHERE id = :i AND owner_id = :u"), {"i": kid, "u": user.id}).one_or_none()
    if r is None:
        raise HTTPException(404, "not_found")
    return {"id": str(r.id), "title": r.title, "body": r.body}


@lib.post("/agent/knowledge", status_code=201)
def add_knowledge(body: KnowledgeIn, request: Request, user: Annotated[UserCtx, Depends(person)]) -> dict:
    with request_session(get_factory(request), user.id) as s:
        if s.execute(text("SELECT count(*) FROM agent_knowledge WHERE owner_id = :u"), {"u": user.id}).scalar_one() >= MAX_KNOWLEDGE:
            raise HTTPException(409, "knowledge_limit")
        kid = s.execute(text("INSERT INTO agent_knowledge (owner_id, title, body) VALUES (:u, :t, :b) RETURNING id"), {"u": user.id, "t": body.title.strip(), "b": body.body}).scalar_one()
    return {"id": str(kid)}


@lib.delete("/agent/knowledge/{kid}", status_code=204)
def delete_knowledge(kid: uuid.UUID, request: Request, user: Annotated[UserCtx, Depends(person)]) -> Response:
    with request_session(get_factory(request), user.id) as s:
        if not s.execute(text("DELETE FROM agent_knowledge WHERE id = :i AND owner_id = :u"), {"i": kid, "u": user.id}).rowcount:
            raise HTTPException(404, "not_found")
    return Response(status_code=204)
