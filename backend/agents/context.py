from __future__ import annotations

import asyncio
import contextvars
import secrets
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


@dataclass
class SessionContext:
    uid: str
    workspace_token: str | None = None
    timezone: str = "Asia/Kolkata"
    utc_offset_minutes: int = 330
    device_type: str = "laptop"
    city: str = ""
    contacts_snapshot: list[dict[str, Any]] = field(default_factory=list)
    memories_snapshot: list[dict[str, Any]] = field(default_factory=list)
    emitter: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    pending_confirmations: dict[str, asyncio.Future[bool]] = field(default_factory=dict)

    async def emit(self, payload: dict[str, Any]) -> None:
        if self.emitter is not None:
            await self.emitter(payload)

    async def request_confirmation(
        self,
        tool_name: str,
        summary: str,
        details: dict[str, str],
        timeout_seconds: float = 60.0,
    ) -> bool:
        """
        Human-in-the-Loop confirmation gate for mutating Workspace/device actions.
        Emits a `confirm_action` WebSocket frame and awaits `confirm_action_result`.
        """
        if self.emitter is None:
            return False

        call_id = f"confirm_{secrets.token_hex(6)}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        self.pending_confirmations[call_id] = future

        try:
            await self.emit(
                {
                    "type": "confirm_action",
                    "callId": call_id,
                    "toolName": tool_name,
                    "summary": summary,
                    "details": {str(k): str(v) for k, v in details.items()},
                }
            )
            approved = await asyncio.wait_for(future, timeout=timeout_seconds)
            return bool(approved)
        except asyncio.TimeoutError:
            return False
        finally:
            self.pending_confirmations.pop(call_id, None)

    def resolve_confirmation(self, call_id: str, approved: bool) -> bool:
        future = self.pending_confirmations.get(call_id)
        if future is not None and not future.done():
            future.set_result(bool(approved))
            return True
        return False

    def cancel_all_confirmations(self) -> None:
        for call_id, future in list(self.pending_confirmations.items()):
            if not future.done():
                future.set_result(False)
            self.pending_confirmations.pop(call_id, None)


active_session_ctx: contextvars.ContextVar[SessionContext | None] = contextvars.ContextVar(
    "active_session_ctx",
    default=None,
)


def get_session_context() -> SessionContext:
    ctx = active_session_ctx.get()
    if ctx is None:
        return SessionContext(uid="")
    return ctx
