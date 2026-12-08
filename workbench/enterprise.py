"""Enterprise application; legacy unauthenticated query routes are not mounted."""

import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis import Redis
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .api.knowledge import router
from .settings import Settings
from .storage.database import Database

logger = logging.getLogger(__name__)


class BodyLimit:
    def __init__(self, app, limit):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        size = 0

        async def limited_receive():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > self.limit:
                from starlette.exceptions import HTTPException

                raise HTTPException(413, "请求超过上传大小限制")
            return message

        await self.app(scope, limited_receive, send)


def create_enterprise_app(settings=None, database=None, static=None):
    settings = settings or Settings.from_env()
    database = database or Database(settings.database_url)
    app = FastAPI(title="企业知识管理平台", version="0.2.0")
    app.state.database, app.state.settings = database, settings
    if settings.max_upload_bytes:
        app.add_middleware(BodyLimit, limit=settings.max_upload_bytes + 64 * 1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-Requested-With", "If-Match"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = uuid.uuid4().hex
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if (
                origin and origin not in settings.allowed_origins
            ) or request.headers.get("x-requested-with") != "GraphRAG":
                return JSONResponse({"detail": "请求来源校验失败"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def request_validation_error(request: Request, exc: RequestValidationError):
        if request.url.path.startswith('/api/admin/settings'):
            # Pydantic includes rejected inputs/context, which may contain secrets.
            # Do not reflect arbitrary user-supplied nested field names either.
            return JSONResponse({'detail': {'code': 'invalid_request',
                'message': '配置请求格式无效，请检查字段类型、长度和密钥操作'}}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError):
        # Do not expose driver messages, SQL parameters, or connection credentials.
        logger.error(
            "Database operation failed: %s path=%s",
            type(exc).__name__,
            request.url.path,
        )
        return JSONResponse(
            {"detail": "数据库暂不可用或操作冲突，请稍后重试"}, status_code=503
        )

    @app.get("/api/health/live")
    def live():
        return {"status": "alive", "mode": "enterprise"}

    @app.get("/api/health/ready")
    def ready():
        dependencies = {}
        try:
            with database.engine.connect() as db:
                version = db.scalar(text("SELECT version_num FROM alembic_version"))
            dependencies["postgresql"] = (
                "ready" if version == "0b72c83d91a4" else "migration_required"
            )
        except SQLAlchemyError:
            dependencies["postgresql"] = "unavailable"
        try:
            client = Redis.from_url(
                settings.redis_url, socket_connect_timeout=1, socket_timeout=1
            )
            try:
                client.ping()
            finally:
                client.close()
            dependencies["redis"] = "ready"
        except Exception:
            dependencies["redis"] = "unavailable"
        status = (
            "ready" if all(v == "ready" for v in dependencies.values()) else "degraded"
        )
        return JSONResponse(
            {"status": status, "dependencies": dependencies, "query_ready": False},
            status_code=200 if status == "ready" else 503,
        )

    @app.get("/api/health")
    def health():
        return {
            "mode": "enterprise",
            "index_ready": False,
            "methods": [],
            "knowledge_management": True,
            "enterprise_rag": True,
            "detail": "问答按已授权知识库的完整发布版本开放；配置状态在问答页查看。",
        }

    from workbench.api.media import router as media_router

    app.include_router(media_router(database, settings))
    app.include_router(router(database, settings))
    from workbench.api.chat import router as chat_router

    app.include_router(chat_router(database, settings))
    from workbench.api.evaluations import router as evaluation_router

    app.include_router(evaluation_router(database))
    from workbench.api.graph import router as graph_router

    app.include_router(graph_router(database))

    from workbench.api.admin_settings import router as settings_router

    app.include_router(settings_router(database))

    from workbench.api.tasks import router as tasks_router

    app.include_router(tasks_router(database, settings))

    # Do not let the SPA fallback turn missing API endpoints into HTTP 200 HTML.
    @app.api_route(
        "/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"]
    )
    def api_not_found(path: str):
        return JSONResponse(
            {"detail": "接口未开放；企业问答链路尚在建设"}, status_code=404
        )

    static_dir = (
        Path(static)
        if static
        else Path(__file__).resolve().parents[1] / "web" / "dist" / "client"
    )
    if (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="web")
    from workbench.configuration.runtime import acknowledge
    acknowledge('api')
    return app
