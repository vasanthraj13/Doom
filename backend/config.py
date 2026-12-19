from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_ORIGINS = [
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:8000",
]


def _load_dotenv_if_present() -> None:
    for env_path in (_ROOT_DIR / ".env", _ROOT_DIR / ".env.local", Path.cwd() / ".env"):
        if not env_path.exists():
            continue
        with open(env_path, "r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                key = key.strip()
                value = value.strip().strip("'\"")
                if key and key not in os.environ and value:
                    os.environ[key] = value


def _load_firebase_applet_defaults() -> tuple[str, str]:
    cfg_path = _ROOT_DIR / "firebase-applet-config.json"
    if cfg_path.exists():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            return (
                str(data.get("projectId") or "").strip(),
                str(data.get("firestoreDatabaseId") or "(default)").strip(),
            )
        except Exception:
            pass
    return ("", "(default)")


_load_dotenv_if_present()
_DEFAULT_FIREBASE_PROJECT_ID, _DEFAULT_FIRESTORE_DB_ID = _load_firebase_applet_defaults()


class Settings(BaseSettings):
    """Unified runtime configuration validated via Pydantic BaseSettings."""

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_DIR / ".env"), str(_ROOT_DIR / ".env.local")),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    env: Literal["development", "production", "test"] = Field(
        default="development",
        validation_alias="ENV",
    )
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    google_maps_api_key: str = Field(default="", validation_alias="GOOGLE_MAPS_API_KEY")
    firebase_project_id: str = Field(
        default=_DEFAULT_FIREBASE_PROJECT_ID or "gen-lang-client-0058566544",
        validation_alias="FIREBASE_PROJECT_ID",
    )
    firestore_database_id: str = Field(
        default=_DEFAULT_FIRESTORE_DB_ID or "(default)",
        validation_alias="FIRESTORE_DATABASE_ID",
    )
    doom_live_model: str = Field(
        default="gemini-3.8-live",
        validation_alias="DOOM_LIVE_MODEL",
    )
    doom_live_thinking_model: str = Field(
        default="gemini-3.8-live-extended-thinking",
        validation_alias="DOOM_LIVE_THINKING_MODEL",
    )
    doom_agent_model: str = Field(
        default="gemini-3.8-flash",
        validation_alias="DOOM_AGENT_MODEL",
    )
    # BCP-47 hint(s) for speech recognition. Comma-separate for multilingual
    # users (e.g. "en-IN,hi-IN"). Leave empty to let Gemini auto-detect.
    doom_voice_language: str = Field(
        default="en-IN",
        validation_alias="DOOM_VOICE_LANGUAGE",
    )
    # End-of-speech silence before Gemini commits a turn. Lower = faster
    # replies; higher = more tolerant of pauses/accents. 450ms is a fast but
    # natural default. Override with DOOM_VAD_SILENCE_MS if needed.
    doom_vad_silence_ms: int = Field(
        default=450,
        ge=200,
        le=3000,
        validation_alias="DOOM_VAD_SILENCE_MS",
    )
    # Audio kept before detected speech so the first syllable is not clipped.
    doom_vad_prefix_padding_ms: int = Field(
        default=200,
        ge=0,
        le=2000,
        validation_alias="DOOM_VAD_PREFIX_PADDING_MS",
    )
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(_DEFAULT_ORIGINS),
        validation_alias="ALLOWED_ORIGINS",
    )
    host: str = Field(default="0.0.0.0", validation_alias="HOST")
    port: int = Field(default=8000, validation_alias="PORT")
    rate_limit_http_per_minute: int = Field(
        default=60,
        validation_alias="RATE_LIMIT_HTTP_PER_MINUTE",
    )
    rate_limit_ws_frames_per_second: int = Field(
        default=200,
        validation_alias="RATE_LIMIT_WS_FRAMES_PER_SECOND",
    )
    max_ws_frame_bytes: int = Field(
        default=2_200_000,
        validation_alias="MAX_WS_FRAME_BYTES",
    )
    max_audio_base64_bytes: int = Field(
        default=262_144,
        validation_alias="MAX_AUDIO_BASE64_BYTES",
    )
    max_image_base64_bytes: int = Field(
        default=2_097_152,
        validation_alias="MAX_IMAGE_BASE64_BYTES",
    )

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, value: Any) -> str:
        raw = str(
            value
            or os.getenv("ENV")
            or os.getenv("ENVIRONMENT")
            or os.getenv("NODE_ENV")
            or "development"
        ).strip().lower()
        if raw in {"production", "prod"}:
            return "production"
        if raw in {"test", "testing"}:
            return "test"
        return "development"

    @field_validator("gemini_api_key", mode="before")
    @classmethod
    def _resolve_gemini_key(cls, value: Any) -> str:
        if "GEMINI_API_KEY" in os.environ:
            raw_env = os.environ.get("GEMINI_API_KEY", "").strip()
            if not raw_env:
                return ""
            return str(value or raw_env).strip()
        key = str(value or os.getenv("GOOGLE_API_KEY") or "").strip()
        return key

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _parse_origins(cls, value: Any) -> list[str]:
        if isinstance(value, list):
            items = [str(v).strip() for v in value if str(v).strip()]
            return items or list(_DEFAULT_ORIGINS)
        if isinstance(value, str):
            items = [item.strip() for item in value.split(",") if item.strip()]
            return items or list(_DEFAULT_ORIGINS)
        return list(_DEFAULT_ORIGINS)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def validate_startup_settings(cfg: Settings | None = None) -> Settings:
    settings = cfg or get_settings()
    if settings.env != "test" and not settings.gemini_api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is required when ENV is not 'test'."
        )
    if not settings.firebase_project_id:
        raise RuntimeError("FIREBASE_PROJECT_ID is required.")
    return settings
