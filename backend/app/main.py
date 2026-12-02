"""FastAPI application entrypoint, security middleware stack, and background monitor loops."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import select, text
from starlette.routing import Match
from starlette.types import Scope

from . import __version__
from .config import Settings, get_settings
from .db import close_db, configure_database, get_session_factory, init_db
from .deps import AppRuntime, is_jti_revoked_db
from .models import Bot, User, WorkerNode
from .routers import audit, auth, bots, monitoring, nodes, notebooks, webhooks
from .security import (
    CSRFMiddleware,
    CSRFProtector,
    InMemorySlidingWindowRateLimiter,
    InMemoryTokenBlocklist,
    JWTManager,
    MaxBodySizeMiddleware,
    RateLimitMiddleware,
    RateLimitRule,
    Role,
    SecretVault,
    SecurityHeadersMiddleware,
    build_cors_config,
    build_security_headers_config,
    hash_password,
)
from .services.errors import ApiError, explain_error_text, format_traceback
from .services.events import EventBus
from .services.scheduler import BotSchedulerService
from .services.supervisor import BotSupervisor
from .services.telemetry import TelemetryService
from .services.uptime import check_stale_nodes_and_failover
from .services.webhooks import WebhookDispatcher

logger = logging.getLogger(__name__)


async def _ensure_bootstrap_admin(settings: Settings) -> None:
    if not settings.bootstrap_admin_username or not settings.bootstrap_admin_password:
        return
    session_factory = get_session_factory()
    async with session_factory() as session:
        existing = (
            await session.execute(
                select(User).where(User.username == settings.bootstrap_admin_username)
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                User(
                    username=settings.bootstrap_admin_username,
                    password_hash=hash_password(settings.bootstrap_admin_password, min_length=8),
                    role=Role.ADMIN.value,
                    is_active=True,
                )
            )
            await session.commit()


async def _ensure_local_node() -> str:
    session_factory = get_session_factory()
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        node = (
            await session.execute(select(WorkerNode).where(WorkerNode.node_type == "local"))
        ).scalar_one_or_none()
        if node is None:
            node = WorkerNode(
                name="local-control-plane",
                node_type="local",
                region="local",
                provider="local",
                status="Online",
                is_primary=True,
                max_bots=20,
                last_heartbeat_at=now,
                capabilities={"engine": "ast_python_worker"},
            )
            session.add(node)
        else:
            node.status = "Online"
            node.last_heartbeat_at = now
        await session.commit()
        return node.id


async def _monitoring_loop(runtime: AppRuntime) -> None:
    session_factory = get_session_factory()
    interval = max(runtime.settings.metrics_sample_interval_seconds, 1)
    while True:
        try:
            async with session_factory() as session:
                await runtime.telemetry.collect_and_record(
                    session,
                    local_node_id=runtime.local_node_id,
                    retention_hours=runtime.settings.metrics_retention_hours,
                    webhook_dispatcher=runtime.webhook_dispatcher,
                )
                await check_stale_nodes_and_failover(
                    session,
                    local_node_id=runtime.local_node_id,
                    heartbeat_timeout_seconds=runtime.settings.node_heartbeat_timeout_seconds,
                    event_bus=runtime.event_bus,
                    webhook_dispatcher=runtime.webhook_dispatcher,
                    local_supervisor=runtime.supervisor,
                )
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Background monitoring tick error: %s", exc)
        await asyncio.sleep(interval)


_RESERVED_SPA_PREFIXES = ("/api", "/ws", "/health")


def _is_reserved_spa_path(path: str) -> bool:
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in _RESERVED_SPA_PREFIXES)


class _SPARoute(APIRoute):
    """Catch-all SPA route that never intercepts /api, /ws, or /health paths."""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        path = str(scope.get("path", ""))
        if _is_reserved_spa_path(path):
            return Match.NONE, {}
        return super().matches(scope)


def _mount_static_spa(app: FastAPI, static_root: Path, index_file: Path) -> None:
    """Register a safe catch-all GET route serving built SPA assets and index.html fallback."""

    async def serve_spa(request: Request, full_path: str = "") -> FileResponse:
        raw_path = request.url.path
        if _is_reserved_spa_path(raw_path):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        raw_asgi_path = request.scope.get("raw_path")
        if isinstance(raw_asgi_path, (bytes, bytearray)):
            raw_decoded = unquote(raw_asgi_path.decode("latin-1"))
            if "\\" in raw_decoded or "\x00" in raw_decoded or ".." in raw_decoded.split("/"):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        cleaned = full_path.lstrip("/")
        if not cleaned:
            return FileResponse(index_file)

        if "\x00" in cleaned or "\\" in cleaned:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        segments = [seg for seg in cleaned.split("/") if seg]
        if any(seg in (".", "..") or seg.startswith(".") for seg in segments):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        candidate = (static_root / cleaned).resolve()
        if not candidate.is_relative_to(static_root):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        if candidate.is_file():
            return FileResponse(candidate)

        if cleaned == "assets" or cleaned.startswith("assets/"):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        return FileResponse(index_file)

    app.router.routes.append(
        _SPARoute("/", endpoint=serve_spa, methods=["GET"], include_in_schema=False)
    )
    app.router.routes.append(
        _SPARoute("/{full_path:path}", endpoint=serve_spa, methods=["GET"], include_in_schema=False)
    )


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application with all security controls and routes."""
    settings = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.workspaces_dir.mkdir(parents=True, exist_ok=True)
        configure_database(settings.database_url)
        await init_db()
        await _ensure_bootstrap_admin(settings)
        local_node_id = await _ensure_local_node()

        vault = SecretVault(settings.master_key)
        blocklist = InMemoryTokenBlocklist()
        jwt_manager = JWTManager(
            settings.jwt_secret,
            access_ttl_seconds=settings.jwt_access_ttl_seconds,
            refresh_ttl_seconds=settings.jwt_refresh_ttl_seconds,
            blocklist=blocklist,
            revocation_hook=is_jti_revoked_db,
        )
        event_bus = EventBus(redis_url=settings.redis_url)
        await event_bus.init_redis()
        telemetry = TelemetryService(event_bus)
        webhook_dispatcher = WebhookDispatcher(
            vault,
            allow_http=settings.webhook_allow_http,
            timeout_seconds=float(settings.webhook_timeout_seconds),
        )
        session_factory = get_session_factory()
        supervisor = BotSupervisor(
            settings=settings,
            session_factory=session_factory,
            event_bus=event_bus,
            vault=vault,
            telemetry=telemetry,
            webhook_dispatcher=webhook_dispatcher,
            local_node_id=local_node_id,
        )

        async def _scheduled_trigger(bot_id: str) -> None:
            async with session_factory() as sess:
                bot = await sess.get(Bot, bot_id)
                if bot is None:
                    return
                await supervisor.start_bot(
                    bot_id,
                    run_mode=bot.run_mode,
                    start_cell=bot.start_cell,
                    end_cell=bot.end_cell,
                )

        scheduler = BotSchedulerService(_scheduled_trigger)
        scheduler.start()
        async with session_factory() as sess:
            await scheduler.load_from_db(sess)

        runtime = AppRuntime(
            settings=settings,
            vault=vault,
            token_blocklist=blocklist,
            jwt_manager=jwt_manager,
            csrf_protector=app_instance.state.csrf_protector,
            rate_limiter=app_instance.state.rate_limiter,
            event_bus=event_bus,
            telemetry=telemetry,
            webhook_dispatcher=webhook_dispatcher,
            supervisor=supervisor,
            scheduler=scheduler,
            local_node_id=local_node_id,
        )
        runtime.monitor_task = asyncio.create_task(_monitoring_loop(runtime))
        app_instance.state.runtime = runtime

        try:
            yield
        finally:
            if runtime.monitor_task and not runtime.monitor_task.done():
                runtime.monitor_task.cancel()
                try:
                    await runtime.monitor_task
                except asyncio.CancelledError:
                    pass
            scheduler.shutdown()
            await supervisor.shutdown_all()
            await event_bus.close()
            await close_db()

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
    )

    csrf_protector = CSRFProtector(
        secret_key=settings.jwt_secret,
        exempt_paths=("/api/auth/login", "/api/auth/register", "/api/auth/refresh"),
        allow_bearer_without_cookies=True,
    )
    rate_limiter = InMemorySlidingWindowRateLimiter()
    app.state.csrf_protector = csrf_protector
    app.state.rate_limiter = rate_limiter

    # Exception handlers returning structured {detail, explanation, traceback, code}
    @app.exception_handler(ApiError)
    async def _handle_api_error(_req: Request, exc: ApiError) -> JSONResponse:
        tb = exc.tb if settings.app_env != "production" else None
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "explanation": exc.explanation,
                "traceback": tb,
                "code": exc.code,
            },
        )

    @app.exception_handler(HTTPException)
    async def _handle_http_exc(_req: Request, exc: HTTPException) -> JSONResponse:
        detail_str = str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": detail_str,
                "explanation": explain_error_text(detail_str),
                "traceback": None,
                "code": f"http_{exc.status_code}",
            },
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_exc(
        _req: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "detail": "Request validation failed.",
                "explanation": "One or more request fields failed schema validation. Check field types and bounds.",
                "traceback": str(exc.errors()) if settings.app_env != "production" else None,
                "code": "validation_error",
            },
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_exc(_req: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception: %s", exc)
        is_prod = settings.app_env == "production"
        tb = None if is_prod else format_traceback(exc)
        detail = "Internal server error." if is_prod else (str(exc) or type(exc).__name__)
        explanation = (
            "An unexpected server error occurred. Check the server logs for details."
            if is_prod
            else explain_error_text(str(exc))
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": detail,
                "explanation": explanation,
                "traceback": tb,
                "code": "internal_error",
            },
        )

    # Middleware stack (added inner -> outer; CORSMiddleware outermost)
    app.add_middleware(
        MaxBodySizeMiddleware,
        max_bytes=settings.max_upload_bytes + 2 * 1024 * 1024,
    )
    app.add_middleware(
        RateLimitMiddleware,
        limiter=rate_limiter,
        trust_proxy=settings.trust_proxy,
        route_rules=(
            ("/api/auth/login", RateLimitRule(requests=25, window_seconds=60, scope="auth_login")),
            (
                "/api/auth/register",
                RateLimitRule(requests=15, window_seconds=60, scope="auth_register"),
            ),
            (
                "/api/bots/upload",
                RateLimitRule(requests=30, window_seconds=60, scope="bot_upload"),
            ),
            (
                "/api/bots/import-git",
                RateLimitRule(requests=20, window_seconds=60, scope="bot_import"),
            ),
        ),
        default_rule=RateLimitRule(requests=600, window_seconds=60, scope="api_default"),
    )
    app.add_middleware(CSRFMiddleware, protector=csrf_protector)
    app.add_middleware(
        SecurityHeadersMiddleware,
        config=build_security_headers_config(
            enable_hsts=settings.enable_hsts,
            allow_embed_origins=settings.allow_embed_origins,
        ),
    )
    cors_kwargs = build_cors_config(settings.cors_origins)
    app.add_middleware(CORSMiddleware, **cors_kwargs)

    # Health endpoints
    @app.get("/health")
    @app.get("/api/health")
    async def healthcheck() -> dict[str, str]:
        db_status = "ok"
        try:
            session_factory = get_session_factory()
            async with session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            db_status = "error"
        return {
            "status": "ok" if db_status == "ok" else "degraded",
            "database": db_status,
            "engine": "ast_python_worker",
            "version": __version__,
        }

    # Include routers
    app.include_router(auth.router)
    app.include_router(bots.router)
    app.include_router(bots.ws_router)
    app.include_router(notebooks.router)
    app.include_router(monitoring.router)
    app.include_router(monitoring.ws_router)
    app.include_router(nodes.router)
    app.include_router(webhooks.router)
    app.include_router(audit.router)

    if settings.serve_static_dir is not None:
        static_root = settings.serve_static_dir.resolve()
        index_file = static_root / "index.html"
        if index_file.is_file():
            _mount_static_spa(app, static_root, index_file)
        else:
            logger.warning(
                "SERVE_STATIC_DIR=%s does not contain index.html; static SPA hosting disabled.",
                static_root,
            )

    return app


app = create_app()
