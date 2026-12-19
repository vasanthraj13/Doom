from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from collections import Counter
from contextlib import suppress
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from backend.agents.context import SessionContext, active_session_ctx
from backend.agents.live_orchestrator import LiveOrchestrator, classify_intent_route
from backend.config import get_settings
from backend.core.sanitizer import redact_sensitive_text
from backend.core.schemas import (
    WsAudioFrame,
    WsAudioStreamEndFrame,
    WsClientFrameAdapter,
    WsConfirmActionResultFrame,
    WsContactsSyncFrame,
    WsInitFrame,
    WsMemoriesSyncFrame,
    WsTextFrame,
    WsVisionFrame,
    WsWorkspaceTokenFrame,
)
from backend.core.security import (
    AuthenticatedUser,
    AuthError,
    RateLimitExceeded,
    rate_limiter,
    verify_firebase_token,
)

logger = logging.getLogger("doom.ws")
ws_router = APIRouter()


class VoiceSessionMetrics:
    """Per-session counters for live voice WebSocket diagnostics."""

    def __init__(self, uid: str) -> None:
        self.uid = uid
        self.frames_in = 0
        self.bytes_forwarded = 0
        self.audio_chunks_out = 0
        self.dropped_or_unknown = 0
        self.events_by_type: Counter[str] = Counter()


def create_orchestrator(ctx: SessionContext | None = None) -> LiveOrchestrator:
    settings = get_settings()
    return LiveOrchestrator(
        gemini_api_key=settings.gemini_api_key,
        live_model=settings.doom_live_model,
        thinking_model=settings.doom_live_thinking_model,
        voice_language=settings.doom_voice_language,
        vad_silence_ms=settings.doom_vad_silence_ms,
        vad_prefix_padding_ms=settings.doom_vad_prefix_padding_ms,
        ctx=ctx,
    )


@ws_router.websocket("/ws/live")
async def live_voice_endpoint(websocket: WebSocket) -> None:
    import time
    t0 = time.monotonic()
    await websocket.accept()
    logger.info("[WS] websocket.accept() done (%.2fs)", time.monotonic() - t0)
    settings = get_settings()
    send_lock = asyncio.Lock()

    async def safe_send(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_text(json.dumps(payload))

    async def send_error_and_close(
        message: str,
        code: int | None = None,
        error_code: str = "WS_SESSION_ERROR",
    ) -> None:
        safe_msg = redact_sensitive_text(message, 400) or "Session error."
        with suppress(Exception):
            await safe_send({"type": "error", "code": error_code, "message": safe_msg})
        if code is not None:
            with suppress(Exception):
                await websocket.close(code=code)

    ctx: SessionContext | None = None

    try:
        try:
            raw_init = await asyncio.wait_for(websocket.receive_text(), timeout=15.0)
        except asyncio.TimeoutError:
            await send_error_and_close(
                "Timed out waiting for init frame.",
                code=4001,
                error_code="INIT_TIMEOUT",
            )
            return

        if len(raw_init.encode("utf-8")) > settings.max_ws_frame_bytes:
            await send_error_and_close(
                "Init frame exceeds maximum allowed size.",
                code=4002,
                error_code="FRAME_TOO_LARGE",
            )
            return

        try:
            init_payload = json.loads(raw_init)
            init_frame = WsInitFrame.model_validate(init_payload)
        except (json.JSONDecodeError, ValidationError) as exc:
            await send_error_and_close(
                f"Invalid init frame: {exc}",
                code=4001,
                error_code="INVALID_INIT_FRAME",
            )
            return

        mock_live_mode = (
            settings.env == "test" and os.getenv("DOOM_TEST_MOCK_LIVE") == "1"
        )
        if not mock_live_mode and not settings.gemini_api_key:
            await send_error_and_close(
                "Server missing GEMINI_API_KEY configuration.",
                code=1011,
                error_code="MISSING_GEMINI_API_KEY",
            )
            return

        # Verify auth and open Gemini Live in parallel. Token verification can be
        # slow on first request (JWKS/certs); Gemini connect is also network-bound.
        # Running them together cuts startup latency significantly.
        auth_task = asyncio.create_task(
            asyncio.to_thread(verify_firebase_token, init_frame.idToken)
        )
        live_task: asyncio.Task[Any] | None = None
        orchestrator: LiveOrchestrator | None = None
        selected_model = (
            settings.doom_live_thinking_model
            if init_frame.thinkingMode == "extended"
            else settings.doom_live_model
        )

        try:
            if not mock_live_mode:
                from google.genai import types as genai_types  # noqa: F401

                # Start Gemini connect immediately; we still gate session_ready on auth.
                orchestrator = LiveOrchestrator(
                    gemini_api_key=settings.gemini_api_key,
                    live_model=settings.doom_live_model,
                    thinking_model=settings.doom_live_thinking_model,
                    voice_language=settings.doom_voice_language,
                    vad_silence_ms=settings.doom_vad_silence_ms,
                    vad_prefix_padding_ms=settings.doom_vad_prefix_padding_ms,
                    ctx=None,
                )
                live_task = asyncio.create_task(
                    orchestrator.open_live_session(
                        voice_name=init_frame.voiceName,
                        thinking_mode=init_frame.thinkingMode,
                    )
                )

            user: AuthenticatedUser = await auth_task
            logger.info("[WS] Firebase token verified uid=%s (%.2fs)", user.uid, time.monotonic() - t0)
            metrics = VoiceSessionMetrics(uid=user.uid)

            ctx = SessionContext(
                uid=user.uid,
                workspace_token=init_frame.workspaceToken,
                timezone=init_frame.timezone,
                utc_offset_minutes=init_frame.utcOffsetMinutes,
                device_type=init_frame.deviceType,
                city=init_frame.city,
                contacts_snapshot=[c.model_dump() for c in init_frame.contacts],
                memories_snapshot=[m.model_dump() for m in init_frame.memories],
                emitter=safe_send,
            )
            ctx_token = active_session_ctx.set(ctx)
        except AuthError as exc:
            if live_task is not None and not live_task.done():
                live_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    live_cm = await live_task
                    with suppress(Exception):
                        await live_cm.__aexit__(None, None, None)
            await send_error_and_close(exc.message, code=4003, error_code=exc.code)
            return
        except Exception:
            if live_task is not None and not live_task.done():
                live_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    live_cm = await live_task
                    with suppress(Exception):
                        await live_cm.__aexit__(None, None, None)
            raise

        try:
            if mock_live_mode:
                await safe_send(
                    {
                        "type": "session_ready",
                        "voiceName": init_frame.voiceName,
                        "thinkingMode": init_frame.thinkingMode,
                    }
                )
                await _run_mock_loop(
                    websocket=websocket,
                    user=user,
                    ctx=ctx,
                    safe_send=safe_send,
                    metrics=metrics,
                    settings=settings,
                )
                return

            assert live_task is not None and orchestrator is not None
            # Bind the authenticated session context after auth completes.
            orchestrator._ctx = ctx
            from google.genai import types

            try:
                logger.info(
                    "[WS] uid=%s waiting for Gemini Live session model=%s voice=%s thinking=%s (%.2fs)",
                    user.uid, selected_model, init_frame.voiceName, init_frame.thinkingMode,
                    time.monotonic() - t0,
                )
                live_cm = await live_task
                async with live_cm as live_session:
                    logger.info(
                        "[WS] uid=%s Gemini Live session CONNECTED, sending session_ready (%.2fs)",
                        user.uid, time.monotonic() - t0,
                    )
                    await safe_send(
                        {
                            "type": "session_ready",
                            "voiceName": init_frame.voiceName,
                            "thinkingMode": init_frame.thinkingMode,
                            "model": selected_model,
                        }
                    )
                    async def pump_upstream() -> None:
                        try:
                            # google-genai's AsyncSession.receive() yields exactly one
                            # complete model turn and then stops. Re-open it for every
                            # turn so the live conversation continues after the first
                            # reply instead of tearing the session down.
                            while True:
                                received_any = False
                                async for msg in live_session.receive():
                                    received_any = True
                                    await orchestrator.handle_live_message(
                                        msg=msg,
                                        live_session=live_session,
                                        ctx=ctx,
                                        send_fn=safe_send,
                                        thinking_mode=init_frame.thinkingMode,
                                        metrics=metrics,
                                    )
                                if not received_any:
                                    logger.info(
                                        "Gemini Live receive stream ended (uid=%s, model=%s)",
                                        user.uid,
                                        selected_model,
                                    )
                                    break
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            logger.exception(
                                "Gemini Live upstream error (uid=%s, model=%s): %s",
                                user.uid,
                                selected_model,
                                redact_sensitive_text(str(exc)),
                            )
                            raise

                    async def pump_downstream() -> None:
                        while True:
                            raw = await websocket.receive_text()
                            if len(raw.encode("utf-8")) > settings.max_ws_frame_bytes:
                                metrics.dropped_or_unknown += 1
                                await safe_send(
                                    {
                                        "type": "error",
                                        "code": "FRAME_TOO_LARGE",
                                        "message": "Frame exceeds maximum allowed size.",
                                    }
                                )
                                continue

                            rate_limiter.check(
                                user.uid,
                                bucket="ws",
                                limit=settings.rate_limit_ws_frames_per_second,
                                window_seconds=1.0,
                            )

                            try:
                                parsed_json = json.loads(raw)
                                frame = WsClientFrameAdapter.validate_python(parsed_json)
                            except (json.JSONDecodeError, ValidationError) as val_exc:
                                metrics.dropped_or_unknown += 1
                                await safe_send(
                                    {
                                        "type": "error",
                                        "code": "INVALID_FRAME",
                                        "message": redact_sensitive_text(f"Invalid frame: {val_exc}", 240),
                                    }
                                )
                                continue

                            if isinstance(frame, WsAudioFrame):
                                pcm_bytes = base64.b64decode(frame.audio or "")
                                metrics.frames_in += 1
                                metrics.bytes_forwarded += len(pcm_bytes)
                                await live_session.send_realtime_input(
                                    audio=types.Blob(data=pcm_bytes, mime_type="audio/pcm;rate=16000")
                                )
                            elif isinstance(frame, WsVisionFrame):
                                img_bytes = base64.b64decode(frame.image)
                                await live_session.send_realtime_input(
                                    video=types.Blob(data=img_bytes, mime_type="image/jpeg")
                                )
                            elif isinstance(frame, WsTextFrame):
                                route = classify_intent_route(frame.text)
                                await safe_send({"type": "agent_route", "agent": route})
                                await live_session.send_client_content(
                                    turns=types.Content(
                                        role="user",
                                        parts=[types.Part.from_text(text=frame.text)],
                                    ),
                                    turn_complete=True,
                                )
                            elif isinstance(frame, WsConfirmActionResultFrame):
                                ctx.resolve_confirmation(frame.callId, frame.approved)
                            elif isinstance(frame, WsWorkspaceTokenFrame):
                                ctx.workspace_token = frame.workspaceToken
                            elif isinstance(frame, WsContactsSyncFrame):
                                ctx.contacts_snapshot = [c.model_dump() for c in frame.contacts]
                            elif isinstance(frame, WsMemoriesSyncFrame):
                                ctx.memories_snapshot = [m.model_dump() for m in frame.memories]
                            elif isinstance(frame, WsAudioStreamEndFrame):
                                with suppress(Exception):
                                    await live_session.send_realtime_input(audio_stream_end=True)

                    # Warm the upstream receive loop immediately so first audio turn
                    # does not pay task scheduling/setup latency.
                    upstream_task = asyncio.create_task(pump_upstream())
                    downstream_task = asyncio.create_task(pump_downstream())

                    if init_frame.initialPrompt:
                        await live_session.send_client_content(
                            turns=types.Content(
                                role="user",
                                parts=[types.Part.from_text(text=init_frame.initialPrompt)],
                            ),
                            turn_complete=True,
                        )

                    done, pending = await asyncio.wait(
                        {upstream_task, downstream_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task
                    for task in done:
                        exc = task.exception()
                        if exc and not isinstance(exc, WebSocketDisconnect):
                            raise exc
            except WebSocketDisconnect:
                raise
            except RateLimitExceeded:
                raise
            except Exception as live_exc:
                err_text = redact_sensitive_text(str(live_exc), 320)
                lower_err = err_text.lower()
                if "api key" in lower_err or "permission" in lower_err or "unauthenticated" in lower_err or "401" in lower_err or "403" in lower_err:
                    err_code = "GEMINI_AUTH_ERROR"
                elif "not found" in lower_err or "model" in lower_err or "1008" in lower_err or "404" in lower_err:
                    err_code = "GEMINI_MODEL_ERROR"
                else:
                    err_code = "GEMINI_LIVE_CONNECT_ERROR"
                logger.error(
                    "Gemini Live connection failed (uid=%s, code=%s, model=%s): %s",
                    user.uid,
                    err_code,
                    selected_model,
                    err_text,
                )
                await send_error_and_close(
                    f"Gemini Live session failed ({selected_model}): {err_text}",
                    code=1011,
                    error_code=err_code,
                )
                return
        finally:
            if ctx is not None:
                ctx.cancel_all_confirmations()
            active_session_ctx.reset(ctx_token)

    except WebSocketDisconnect:
        return
    except AuthError as exc:
        await send_error_and_close(exc.message, code=4001, error_code=exc.code)
    except RateLimitExceeded as exc:
        await send_error_and_close(str(exc), code=4008, error_code="RATE_LIMITED")
    except Exception as exc:
        logger.exception("Unhandled WebSocket error: %s", redact_sensitive_text(str(exc)))
        if settings.env == "production":
            await send_error_and_close("Internal server error.", code=1011, error_code="INTERNAL_ERROR")
        else:
            await send_error_and_close(
                redact_sensitive_text(f"Session error: {exc}", 300),
                code=1011,
                error_code="INTERNAL_ERROR",
            )


async def _run_mock_loop(
    websocket: WebSocket,
    user: AuthenticatedUser,
    ctx: SessionContext,
    safe_send: Any,
    metrics: VoiceSessionMetrics,
    settings: Any,
) -> None:
    """Deterministic mock frame loop active only when ENV=test and DOOM_TEST_MOCK_LIVE=1."""
    from backend.agents.live_orchestrator import execute_tool_call

    while True:
        raw = await websocket.receive_text()
        if len(raw.encode("utf-8")) > settings.max_ws_frame_bytes:
            await safe_send({"type": "error", "message": "Frame exceeds maximum allowed size."})
            continue

        rate_limiter.check(
            user.uid,
            bucket="ws",
            limit=settings.rate_limit_ws_frames_per_second,
            window_seconds=1.0,
        )

        try:
            parsed = json.loads(raw)
            frame = WsClientFrameAdapter.validate_python(parsed)
        except (json.JSONDecodeError, ValidationError) as exc:
            metrics.dropped_or_unknown += 1
            await safe_send({"type": "error", "message": redact_sensitive_text(f"Invalid frame: {exc}", 240)})
            continue

        if isinstance(frame, WsAudioFrame):
            pcm_bytes = base64.b64decode(frame.audio or "")
            metrics.frames_in += 1
            metrics.bytes_forwarded += len(pcm_bytes)
        elif isinstance(frame, WsConfirmActionResultFrame):
            ctx.resolve_confirmation(frame.callId, frame.approved)
        elif isinstance(frame, WsWorkspaceTokenFrame):
            ctx.workspace_token = frame.workspaceToken
        elif isinstance(frame, WsContactsSyncFrame):
            ctx.contacts_snapshot = [c.model_dump() for c in frame.contacts]
        elif isinstance(frame, WsMemoriesSyncFrame):
            ctx.memories_snapshot = [m.model_dump() for m in frame.memories]
        elif isinstance(frame, WsTextFrame):
            route = classify_intent_route(frame.text)
            await safe_send({"type": "agent_route", "agent": route})
            if frame.text.startswith("__tool__:"):
                # Allow deterministic tool test execution inside confirm_action async task
                _, tool_payload = frame.text.split(":", 1)
                tool_spec = json.loads(tool_payload)

                async def _run_test_tool() -> None:
                    tok = active_session_ctx.set(ctx)
                    try:
                        agent, res = await execute_tool_call(
                            tool_spec["name"], tool_spec.get("args", {})
                        )
                        await safe_send({"type": "agent_route", "agent": agent})
                        await safe_send({"type": "output_transcript", "text": json.dumps(res)})
                        await safe_send({"type": "turn_complete"})
                    finally:
                        active_session_ctx.reset(tok)

                asyncio.create_task(_run_test_tool())
            else:
                await safe_send({"type": "output_transcript", "text": f"DOOM: {frame.text}"})
                await safe_send({"type": "turn_complete"})
