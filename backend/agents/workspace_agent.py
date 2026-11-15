from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend.agents.context import get_session_context
from backend.agents.device_agent import resolve_flexible_iso
from backend.services import briefing_service, workspace_service


def _require_workspace_token() -> str | None:
    return get_session_context().workspace_token


async def gmail_list_messages(query: str = "", max_results: int = 8) -> dict[str, Any]:
    """Search or list recent emails from Gmail."""
    token = _require_workspace_token()
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}
    return await workspace_service.list_gmail_messages(token, query=query, max_results=max_results)


async def gmail_read_message(message_id: str) -> dict[str, Any]:
    """Read a specific Gmail message by ID."""
    token = _require_workspace_token()
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}
    return await workspace_service.read_gmail_message(token, message_id=message_id)


async def gmail_create_draft(to: str, subject: str, body: str) -> dict[str, Any]:
    """
    Create a Gmail draft ONLY after Human-in-the-Loop user approval via ConfirmActionModal.
    """
    ctx = get_session_context()
    token = ctx.workspace_token
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}

    approved = await ctx.request_confirmation(
        tool_name="gmail_create_draft",
        summary=f"Create Gmail draft to {to}",
        details={
            "To": to,
            "Subject": subject,
            "Preview": body[:180],
        },
    )
    if not approved:
        return {"cancelled": True, "reason": "User declined Gmail draft creation."}

    draft = await workspace_service.create_gmail_draft(token, to=to, subject=subject, body=body)
    return {"created": True, "draft": draft}


async def calendar_list_events(
    time_min: str = "",
    time_max: str = "",
    max_results: int = 10,
) -> dict[str, Any]:
    """List upcoming events from the user's primary Google Calendar."""
    token = _require_workspace_token()
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}
    return await workspace_service.list_calendar_events(
        token,
        time_min=time_min or None,
        time_max=time_max or None,
        max_results=max_results,
    )


async def calendar_create_event(
    summary: str,
    start_datetime: str,
    duration_minutes: int = 45,
    participants: list[str] | None = None,
    description: str = "",
    location: str = "",
) -> dict[str, Any]:
    """
    Create a Google Calendar event ONLY after Human-in-the-Loop confirmation.
    """
    ctx = get_session_context()
    token = ctx.workspace_token
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}

    start_iso = resolve_flexible_iso(start_datetime, ctx.utc_offset_minutes)
    if not start_iso:
        return {"error": "Valid start_datetime (ISO or clock time) is required."}

    start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    end_dt = start_dt + timedelta(minutes=max(5, min(duration_minutes, 480)))
    attendees = [p.strip().lower() for p in (participants or []) if "@" in p]

    approved = await ctx.request_confirmation(
        tool_name="calendar_create_event",
        summary=f"Schedule Calendar event: {summary}",
        details={
            "Title": summary,
            "Start": start_dt.isoformat(),
            "End": end_dt.isoformat(),
            "Location": location or "Unspecified",
            "Attendees": ", ".join(attendees) if attendees else "None",
        },
    )
    if not approved:
        return {"cancelled": True, "reason": "User declined Calendar event creation."}

    created = await workspace_service.create_calendar_event(
        token,
        summary=summary,
        start_iso=start_dt.isoformat(),
        end_iso=end_dt.isoformat(),
        description=description,
        location=location,
        attendees=attendees,
    )
    return {"created": True, "event": created}


async def drive_search_files(query: str = "", page_size: int = 10) -> dict[str, Any]:
    """Search Google Drive files by filename."""
    token = _require_workspace_token()
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}
    return await workspace_service.search_drive_files(token, query=query, page_size=page_size)


async def read_google_doc(document_id: str) -> dict[str, Any]:
    """Read text content from a Google Doc by document ID."""
    token = _require_workspace_token()
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}
    return await workspace_service.read_google_doc(token, document_id=document_id)


async def create_drive_note(title: str, content: str) -> dict[str, Any]:
    """Create a plain-text note in Google Drive after Human-in-the-Loop confirmation."""
    ctx = get_session_context()
    token = ctx.workspace_token
    if not token:
        return {"error": "Google Workspace is not connected. Ask the user to click Connect Workspace."}

    approved = await ctx.request_confirmation(
        tool_name="create_drive_note",
        summary=f"Save Google Drive note: {title}",
        details={
            "Title": title,
            "Preview": content[:180],
        },
    )
    if not approved:
        return {"cancelled": True, "reason": "User declined Drive note creation."}

    created = await workspace_service.create_drive_note(token, title=title, content=content)
    return {"created": True, "file": created}


async def get_daily_briefing(city: str = "") -> dict[str, Any]:
    """Generate proactive daily briefing (time, weather, today's schedule, unread emails, reminders)."""
    ctx = get_session_context()
    return await briefing_service.generate_daily_briefing(
        uid=ctx.uid or "anonymous",
        timezone_name=ctx.timezone,
        utc_offset_minutes=ctx.utc_offset_minutes,
        city=city or ctx.city,
        workspace_token=ctx.workspace_token,
    )
