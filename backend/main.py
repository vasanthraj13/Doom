from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api.rest_routes import router as rest_router
from backend.api.ws_live import ws_router
from backend.config import get_settings, validate_startup_settings
from backend.core.sanitizer import redact_sensitive_text
from backend.core.security import AuthError, RateLimitExceeded, prewarm_auth
from backend.db.firestore import repository
from backend.services.workspace_service import WorkspaceServiceError

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

logger = logging.getLogger("doom.main")


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        import asyncio

        validate_startup_settings(settings)
        repository.startup_check()
        asyncio.create_task(asyncio.to_thread(prewarm_auth))
        logger.info(
            "DOOM unified backend started (env=%s, project=%s, live_model=%s)",
            settings.env,
            settings.firebase_project_id,
            settings.doom_live_model,
        )
        yield

    application = FastAPI(
        title="DOOM Unified Personal AI Assistant",
        version="2.0.0",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_origin_regex=r"https?://.*",
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Workspace-Token", "X-Firebase-Token"],
    )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(_req: Request, exc: RequestValidationError) -> JSONResponse:
        issues = [
            {
                "path": ".".join(str(p) for p in err.get("loc", [])),
                "message": redact_sensitive_text(err.get("msg", "Invalid input"), 200),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=400,
            content={
                "error": "Validation failed",
                "code": "VALIDATION_ERROR",
                "issues": issues,
            },
        )

    @application.exception_handler(AuthError)
    async def auth_error_handler(_req: Request, exc: AuthError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.message, "code": exc.code},
        )

    @application.exception_handler(WorkspaceServiceError)
    async def workspace_error_handler(_req: Request, exc: WorkspaceServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.message, "code": exc.code},
        )

    @application.exception_handler(RateLimitExceeded)
    async def rate_limit_handler(_req: Request, exc: RateLimitExceeded) -> JSONResponse:
        return JSONResponse(
            status_code=429,
            content={"error": str(exc), "code": "RATE_LIMITED"},
        )

    @application.exception_handler(HTTPException)
    async def http_exception_handler(_req: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict):
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": redact_sensitive_text(str(exc.detail), 300), "code": "HTTP_ERROR"},
        )

    @application.exception_handler(Exception)
    async def global_exception_handler(_req: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled server error: %s", redact_sensitive_text(repr(exc), 500))
        is_prod = get_settings().env == "production"
        return JSONResponse(
            status_code=500,
            content={
                "error": "Internal server error"
                if is_prod
                else redact_sensitive_text(str(exc) or "Unexpected server error", 300),
                "code": "INTERNAL_ERROR",
            },
        )

    application.include_router(rest_router)
    application.include_router(ws_router)

    return application


app = create_app()
