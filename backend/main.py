from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api.rest_routes import router as rest_router
from backend.api.ws_live import ws_router
from backend.config import get_settings, validate_startup_settings
from backend.core.sanitizer import redact_sensitive_text
from backend.core.security import AuthError, RateLimitExceeded
from backend.db.firestore import repository
from backend.services.workspace_service import WorkspaceServiceError

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

logger = logging.getLogger("doom.main")
_DIST_DIR = Path(__file__).resolve().parent.parent / "dist"


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        validate_startup_settings(settings)
        repository.startup_check()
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

    if _DIST_DIR.exists():
        assets_dir = _DIST_DIR / "assets"
        if assets_dir.exists():
            application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @application.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> Any:
            if full_path.startswith("api/") or full_path.startswith("ws/"):
                raise HTTPException(status_code=404, detail={"error": "Not found", "code": "NOT_FOUND"})
            candidate = (_DIST_DIR / full_path).resolve()
            if (
                full_path
                and candidate.is_file()
                and _DIST_DIR.resolve() in candidate.parents
            ):
                return FileResponse(candidate)
            index_file = _DIST_DIR / "index.html"
            if index_file.is_file():
                return FileResponse(index_file)
            raise HTTPException(status_code=404, detail={"error": "SPA build missing", "code": "NOT_FOUND"})

    return application


app = create_app()
