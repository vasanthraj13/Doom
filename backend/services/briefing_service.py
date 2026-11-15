from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.core.sanitizer import sanitize_plain_text
from backend.db.firestore import FirestoreRepository, repository
from backend.services.workspace_service import list_calendar_events, list_gmail_messages


async def _fetch_weather_summary(city: str) -> str:
    clean_city = sanitize_plain_text(city, 120)
    if not clean_city:
        return "Location not set; weather skipped."
    try:
        from backend.config import get_settings

        cfg = get_settings()
        if not cfg.gemini_api_key:
            return f"Weather check unavailable for {clean_city}."

        def _run() -> str:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=cfg.gemini_api_key)
            resp = client.models.generate_content(
                model=cfg.doom_agent_model,
                contents=f"Give today's current weather and temperature in {clean_city} in 1 short sentence.",
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())]
                ),
            )
            return sanitize_plain_text(getattr(resp, "text", "") or "", 300)

        text = await asyncio.to_thread(_run)
        return text or f"Weather unavailable for {clean_city}."
    except Exception:
        return f"Weather lookup unavailable for {clean_city}."


async def generate_daily_briefing(
    uid: str,
    timezone_name: str = "UTC",
    utc_offset_minutes: int = 0,
    city: str = "",
    workspace_token: str | None = None,
    repo: FirestoreRepository = repository,
) -> dict[str, Any]:
    """Compile local date/time, today's Calendar events, priority unread Gmail, reminders, and weather."""
    tz = timezone(timedelta(minutes=utc_offset_minutes))
    now_local = datetime.now(tz)
    start_of_day = now_local.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    end_of_day = now_local.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()

    reminders = repo.list_reminders(uid, limit=10)
    pending_reminders = [r for r in reminders if r.get("status", "pending") == "pending"]

    events: list[dict[str, Any]] = []
    unread_emails: list[dict[str, Any]] = []
    workspace_connected = bool(workspace_token)

    if workspace_token:
        cal_task = list_calendar_events(
            workspace_token,
            time_min=start_of_day,
            time_max=end_of_day,
            max_results=8,
        )
        gmail_task = list_gmail_messages(
            workspace_token,
            query="is:unread",
            max_results=5,
        )
        weather_task = _fetch_weather_summary(city)

        cal_res, gmail_res, weather_summary = await asyncio.gather(
            cal_task, gmail_task, weather_task, return_exceptions=True
        )
        if isinstance(cal_res, dict):
            events = cal_res.get("events", [])
        if isinstance(gmail_res, dict):
            unread_emails = gmail_res.get("messages", [])
        if not isinstance(weather_summary, str):
            weather_summary = "Weather unavailable."
    else:
        weather_summary = await _fetch_weather_summary(city)

    return {
        "localDate": now_local.strftime("%Y-%m-%d"),
        "localTime": now_local.strftime("%I:%M %p"),
        "dayOfWeek": now_local.strftime("%A"),
        "timezone": timezone_name,
        "workspaceConnected": workspace_connected,
        "weather": weather_summary,
        "calendarEventsToday": events,
        "priorityUnreadEmails": unread_emails,
        "pendingReminders": pending_reminders,
    }
