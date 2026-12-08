"""Small local HTTP adapter; official CLI owns initialization and indexing."""
import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .index import IndexRepository, IndexUnavailable, TABLES, records
from . import query
from .conversations import ConversationStore
from .conversation_context import prepare_context

METHODS = ("local", "global", "drift", "basic")
logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=4000)
    method: Literal["local", "global", "drift", "basic"] = "local"
    community_level: int = Field(default=0, ge=0)
    index_version: str | None = None


class CreateConversationRequest(BaseModel):
    index_version: str | None = None


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class BranchRequest(BaseModel):
    turn_index: int = Field(ge=0)


def create_app(root=None, output=None, static=None):
    if os.environ.get("WORKBENCH_DATABASE_URL") and root is None and output is None:
        from .enterprise import create_enterprise_app
        return create_enterprise_app(static=static)
    root = Path(root or os.environ.get("GRAPHRAG_WORKBENCH_ROOT", "workbench-data")).resolve()
    repository = IndexRepository(root, output or os.environ.get("GRAPHRAG_WORKBENCH_OUTPUT"))
    app = FastAPI(title="TraceGraph Workbench", version="0.1.0")
    app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:3000", "http://localhost:3000"],
                       allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type"])

    def conversations():
        return ConversationStore(root)

    def known_conversation(identifier: str):
        try:
            return conversations().get(identifier)
        except KeyError:
            raise HTTPException(404, "对话不存在") from None

    @app.exception_handler(IndexUnavailable)
    async def unavailable(request: Request, exc: IndexUnavailable):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/health")
    def health():
        try:
            snapshot = repository.load()
            return {"index_ready": True, "index_version": snapshot.revision,
                    "synthetic": snapshot.synthetic, "methods": METHODS,
                    "model_configured": any((root / name).is_file() for name in ("settings.yaml", "settings.yml", "settings.json")),
                    "counts": {name: len(snapshot.tables[name]) for name in TABLES}}
        except IndexUnavailable as exc:
            return {"index_ready": False, "methods": [], "detail": str(exc)}

    @app.get("/api/graph")
    def graph(index_version: str | None = None):
        return repository.load(index_version).graph()

    @app.get("/api/database")
    def overview(index_version: str | None = None):
        snapshot = repository.load(index_version)
        return {"index_version": snapshot.revision, "collections": [
            {"id": name, "count": len(snapshot.tables[name])} for name in TABLES]}

    @app.get("/api/database/{name}")
    def table(name: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=200),
              query: str = Query("", max_length=1000), index_version: str | None = None):
        if name not in TABLES:
            raise HTTPException(404, "未知官方索引表")
        snapshot = repository.load(index_version)
        frame = snapshot.tables[name]
        if query:
            needle = query.casefold()
            frame = frame[frame.apply(lambda row: any(needle in str(v).casefold() for v in row), axis=1)]
        return {"fields": list(frame.columns), "rows": records(frame.iloc[offset:offset + limit]),
                "total": len(frame), "offset": offset, "limit": limit, "index_version": snapshot.revision}

    @app.get("/api/sources/{unit_id}")
    def source(unit_id: str, index_version: str | None = None):
        try:
            return repository.load(index_version).source(unit_id)
        except KeyError:
            raise HTTPException(404, "文本块不存在") from None

    @app.get("/api/conversations")
    def list_conversations(query: str = Query("", max_length=200)):
        return conversations().list(query)

    @app.post("/api/conversations", status_code=201)
    def create_conversation(body: CreateConversationRequest):
        snapshot = repository.load(body.index_version)
        return conversations().create(snapshot.revision)

    @app.get("/api/conversations/{identifier}")
    def get_conversation(identifier: str):
        return known_conversation(identifier)

    @app.patch("/api/conversations/{identifier}")
    def rename_conversation(identifier: str, body: RenameConversationRequest):
        try:
            return conversations().rename(identifier, body.title)
        except KeyError:
            raise HTTPException(404, "对话不存在") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.delete("/api/conversations/{identifier}", status_code=204)
    def delete_conversation(identifier: str):
        try:
            conversations().delete(identifier)
        except KeyError:
            raise HTTPException(404, "对话不存在") from None

    @app.post("/api/conversations/{identifier}/branches", status_code=201)
    def branch_conversation(identifier: str, body: BranchRequest):
        try:
            return conversations().branch(identifier, body.turn_index)
        except KeyError:
            raise HTTPException(404, "对话不存在") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/conversations/{identifier}/turns", status_code=201)
    async def add_conversation_turn(identifier: str, body: ChatRequest):
        conversation = known_conversation(identifier)
        if body.index_version and body.index_version != conversation["index_version"]:
            raise HTTPException(409, "对话所属索引版本不同，请新建对话")
        snapshot = repository.load(conversation["index_version"])
        if not body.question.strip():
            raise HTTPException(422, "问题不能为空")
        history, context_state, summary_update = await prepare_context(root, conversation)
        started = time.perf_counter()
        try:
            response = await asyncio.wait_for(
                query.ask(root, snapshot, body.question.strip(), body.method, body.community_level, history=history),
                timeout=300)
        except (FileNotFoundError, ValueError):
            raise HTTPException(503, "请检查 settings.yaml、模型环境变量及向量库配置；模型尚未就绪。") from None
        except TimeoutError:
            raise HTTPException(504, "官方查询超时，请缩小查询范围或检查模型服务。") from None
        except Exception:
            logger.exception("Conversation GraphRAG query failed")
            raise HTTPException(503, "官方 GraphRAG 查询失败，请检查终端日志与模型服务。") from None
        response["duration_ms"] = round((time.perf_counter() - started) * 1000)
        store = conversations()
        if summary_update:
            store.set_summary(identifier, *summary_update)
        saved = store.append(identifier, body.question.strip(), body.method, response)
        return {"conversation": saved, "context_state": context_state}

    @app.post("/api/chat")
    async def chat(body: ChatRequest):
        snapshot = repository.load(body.index_version)
        if not body.question.strip():
            raise HTTPException(422, "问题不能为空")
        try:
            return await asyncio.wait_for(query.ask(root, snapshot, body.question, body.method, body.community_level), timeout=300)
        except (FileNotFoundError, ValueError) as exc:
            logger.warning("GraphRAG configuration failure: %s", type(exc).__name__)
            raise HTTPException(503, "请检查资料目录内的 settings.yaml、模型环境变量及向量库配置；模型尚未就绪。") from None
        except TimeoutError:
            raise HTTPException(504, "官方查询超时，请缩小查询范围或检查模型服务。") from None
        except Exception:
            logger.exception("Official GraphRAG query failed")
            raise HTTPException(503, "官方 GraphRAG 查询失败，请检查终端日志与模型服务。") from None

    static = Path(static or os.environ.get("GRAPHRAG_WORKBENCH_STATIC", Path(__file__).resolve().parents[1] / "web/dist/client"))
    if (static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static, html=True), name="frontend")
    return app


app = create_app()
