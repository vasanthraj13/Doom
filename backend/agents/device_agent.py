from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, quote_plus
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.agents.context import get_session_context
from backend.core.sanitizer import is_safe_deep_link, sanitize_plain_text
from backend.db.firestore import repository
from backend.services.contacts_service import resolve_contact

WELL_KNOWN_APP_URLS: dict[str, str] = {
    "gmail": "https://mail.google.com",
    "calendar": "https://calendar.google.com",
    "drive": "https://drive.google.com",
    "docs": "https://docs.google.com",
    "youtube": "https://www.youtube.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "spotify": "https://open.spotify.com",
    "github": "https://github.com",
    "whatsapp": "https://wa.me/",
    "swiggy": "https://www.swiggy.com",
    "zomato": "https://www.zomato.com",
    "irctc": "https://www.irctc.co.in",
    "phonepe": "https://www.phonepe.com",
    "gpay": "https://pay.google.com",
    "paytm": "https://paytm.com",
}


def normalize_phone(raw_phone: str) -> str:
    cleaned = (raw_phone or "").strip()
    has_plus = cleaned.startswith("+")
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return ""
    return f"+{digits}" if has_plus else digits


def resolve_flexible_iso(raw_time: str, utc_offset_minutes: int = 0) -> str | None:
    raw = (raw_time or "").strip()
    if not raw:
        return None
    tz = timezone(timedelta(minutes=utc_offset_minutes))
    if re.search(r"(Z|[+-]\d{2}:\d{2})$", raw, re.IGNORECASE):
        try:
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return raw
        except ValueError:
            pass
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$", raw):
        with_secs = f"{raw}:00" if len(raw) == 16 else raw
        dt = datetime.fromisoformat(with_secs).replace(tzinfo=tz)
        return dt.isoformat()

    clock = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", raw, re.IGNORECASE)
    if clock:
        hour = int(clock.group(1))
        minute = int(clock.group(2) or 0)
        meridiem = (clock.group(3) or "").lower()
        if meridiem == "pm" and hour < 12:
            hour += 12
        if meridiem == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            now_local = datetime.now(tz)
            target = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if target <= now_local:
                target += timedelta(days=1)
            return target.isoformat()
    return None


async def _dispatch_command(command: dict[str, Any]) -> dict[str, Any]:
    ctx = get_session_context()
    target = command.get("targetDevice", "active")
    if target not in {"mobile", "laptop", "active"}:
        target = "active"
    if target == "active":
        command["targetDevice"] = "laptop" if "laptop" in ctx.device_type else "mobile"
    else:
        command["targetDevice"] = target

    if ctx.uid:
        saved = repository.queue_device_command(ctx.uid, command)
    else:
        saved = command
    await ctx.emit({"type": "device_dispatch", "command": saved})
    return saved


def get_current_time_and_date() -> dict[str, Any]:
    """Return the user's current local date, time, day of week, and timezone (default Asia/Kolkata)."""
    ctx = get_session_context()
    tz_name = (ctx.timezone or "Asia/Kolkata").strip() or "Asia/Kolkata"
    tz: Any
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(minutes=ctx.utc_offset_minutes))

    now = datetime.now(tz)
    offset = now.utcoffset()
    offset_minutes = (
        int(offset.total_seconds() // 60)
        if offset is not None
        else ctx.utc_offset_minutes
    )
    return {
        "iso": now.isoformat(),
        "localDate": now.strftime("%Y-%m-%d"),
        "localTime": now.strftime("%I:%M:%S %p"),
        "dayOfWeek": now.strftime("%A"),
        "timezone": tz_name,
        "utcOffsetMinutes": offset_minutes,
    }


get_current_time = get_current_time_and_date


async def make_phone_call(
    contact_name: str,
    phone_number: str = "",
    platform: str = "phone",
    target_device: str = "active",
) -> dict[str, Any]:
    """Place a phone or WhatsApp call to a saved contact, relationship ('Mom'), or phone number."""
    ctx = get_session_context()
    resolved_name = sanitize_plain_text(contact_name, 120) or "Contact"
    phone = normalize_phone(phone_number)

    if not phone and ctx.uid:
        matches = await resolve_contact(
            ctx.uid,
            resolved_name,
            workspace_token=ctx.workspace_token,
            session_contacts=ctx.contacts_snapshot,
            session_memories=ctx.memories_snapshot,
        )
        with_phone = [m for m in matches if m.get("phone")]
        if len(with_phone) > 1:
            return {
                "needsClarification": True,
                "question": f"Which {resolved_name} would you like to call?",
                "candidates": [
                    {
                        "name": c.get("name"),
                        "relationship": c.get("relationship", ""),
                        "phone": c.get("phone"),
                    }
                    for c in with_phone
                ],
            }
        if len(with_phone) == 1:
            phone = normalize_phone(str(with_phone[0]["phone"]))
            resolved_name = str(with_phone[0].get("name") or resolved_name)

    if not phone:
        return {
            "needsClarification": True,
            "question": f"What is {resolved_name}'s phone number?",
        }

    digits_only = re.sub(r"\D", "", phone)
    safe_platform = "whatsapp" if platform == "whatsapp" else "phone"
    deep_link = (
        f"https://wa.me/{digits_only}" if safe_platform == "whatsapp" else f"tel:{phone}"
    )
    cmd = {
        "id": f"cmd_{secrets.token_hex(6)}",
        "actionType": "make_phone_call",
        "targetDevice": target_device,
        "target": resolved_name,
        "payloadSummary": f"{safe_platform.title()} call {resolved_name} ({phone})",
        "deepLinkUri": deep_link,
    }
    dispatched = await _dispatch_command(cmd)
    return {"dispatched": True, "command": dispatched}


async def send_message(
    recipient_name: str,
    message: str,
    channel: str = "whatsapp",
    recipient_phone: str = "",
    target_device: str = "mobile",
) -> dict[str, Any]:
    """Send a WhatsApp or SMS message deep link to the user's phone."""
    ctx = get_session_context()
    resolved_name = sanitize_plain_text(recipient_name, 120) or "Contact"
    clean_message = sanitize_plain_text(message, 1000)
    phone = normalize_phone(recipient_phone)

    if not phone and ctx.uid:
        matches = await resolve_contact(
            ctx.uid,
            resolved_name,
            workspace_token=ctx.workspace_token,
            session_contacts=ctx.contacts_snapshot,
            session_memories=ctx.memories_snapshot,
        )
        with_phone = [m for m in matches if m.get("phone")]
        if len(with_phone) == 1:
            phone = normalize_phone(str(with_phone[0]["phone"]))
            resolved_name = str(with_phone[0].get("name") or resolved_name)

    if not phone:
        return {
            "needsClarification": True,
            "question": f"What is {resolved_name}'s phone number?",
        }

    digits_only = re.sub(r"\D", "", phone)
    safe_channel = "sms" if channel == "sms" else "whatsapp"
    deep_link = (
        f"sms:{phone}?body={quote(clean_message)}"
        if safe_channel == "sms"
        else f"https://wa.me/{digits_only}?text={quote(clean_message)}"
    )
    cmd = {
        "id": f"cmd_{secrets.token_hex(6)}",
        "actionType": "send_message",
        "targetDevice": target_device,
        "target": f"{resolved_name} ({phone})",
        "payloadSummary": f"{safe_channel.upper()}: {clean_message[:180]}",
        "deepLinkUri": deep_link,
    }
    dispatched = await _dispatch_command(cmd)
    return {"dispatched": True, "command": dispatched}


async def set_alarm_or_timer(
    time: str = "",
    duration_seconds: int = 0,
    label: str = "DOOM Alert",
    mode: str = "",
    target_device: str = "active",
) -> dict[str, Any]:
    """Schedule an alarm, timer, or reminder on the user's device and persist it in Firestore."""
    ctx = get_session_context()
    chosen_mode = (
        mode if mode in {"alarm", "timer"} else ("timer" if duration_seconds > 0 else "alarm")
    )
    scheduled_iso = resolve_flexible_iso(time, ctx.utc_offset_minutes) if time else None
    if not scheduled_iso and duration_seconds > 0:
        tz = timezone(timedelta(minutes=ctx.utc_offset_minutes))
        scheduled_iso = (datetime.now(tz) + timedelta(seconds=duration_seconds)).isoformat()

    if not scheduled_iso:
        return {"error": "Provide a valid clock time (e.g. '06:00' or '7:30 PM') or duration_seconds."}

    clean_label = sanitize_plain_text(label, 120) or "DOOM Alert"
    if ctx.uid:
        repository.save_reminder(
            uid=ctx.uid,
            label=clean_label,
            kind=chosen_mode,
            scheduled_at_iso=scheduled_iso,
        )

    cmd = {
        "id": f"cmd_{secrets.token_hex(6)}",
        "actionType": "set_alarm" if chosen_mode == "alarm" else "system_timer",
        "targetDevice": target_device,
        "target": clean_label,
        "payloadSummary": (
            f'Alarm "{clean_label}" at {scheduled_iso}'
            if chosen_mode == "alarm"
            else f'Timer "{clean_label}" for {duration_seconds}s'
        ),
        "scheduledAtIso": scheduled_iso,
    }
    dispatched = await _dispatch_command(cmd)
    return {"scheduled": True, "mode": chosen_mode, "command": dispatched}


async def open_device_app(
    app_name: str,
    url_or_uri: str = "",
    target_device: str = "active",
) -> dict[str, Any]:
    """Open an app or service URL (Gmail, Calendar, Maps, Swiggy, Zomato, Spotify, etc.)."""
    name = sanitize_plain_text(app_name, 120) or "App"
    candidate_uri = url_or_uri.strip()
    mapped = WELL_KNOWN_APP_URLS.get(name.lower())
    safe_uri = candidate_uri if is_safe_deep_link(candidate_uri) else mapped

    cmd: dict[str, Any] = {
        "id": f"cmd_{secrets.token_hex(6)}",
        "actionType": "open_app",
        "targetDevice": target_device,
        "target": name,
        "payloadSummary": f"Open {name}",
    }
    if safe_uri:
        cmd["deepLinkUri"] = safe_uri
    dispatched = await _dispatch_command(cmd)
    return {"dispatched": True, "command": dispatched}


async def open_navigation(
    destination: str,
    origin: str = "",
    travel_mode: str = "driving",
    target_device: str = "active",
) -> dict[str, Any]:
    """Open Google Maps turn-by-turn navigation to a destination."""
    clean_dest = sanitize_plain_text(destination, 200)
    if not clean_dest:
        return {"error": "Destination is required for navigation."}
    uri = f"https://www.google.com/maps/dir/?api=1&destination={quote_plus(clean_dest)}"
    if origin.strip():
        uri += f"&origin={quote_plus(sanitize_plain_text(origin, 160))}"
    if travel_mode in {"driving", "walking", "bicycling", "transit"}:
        uri += f"&travelmode={travel_mode}"

    cmd = {
        "id": f"cmd_{secrets.token_hex(6)}",
        "actionType": "open_app",
        "targetDevice": target_device,
        "target": f"Navigate to {clean_dest}",
        "payloadSummary": f"Open Maps directions to {clean_dest}",
        "deepLinkUri": uri,
    }
    dispatched = await _dispatch_command(cmd)
    return {"dispatched": True, "deepLinkUri": uri, "command": dispatched}


async def set_device_setting(
    setting: str,
    value: str = "",
    target_device: str = "active",
) -> dict[str, Any]:
    """Adjust an in-app or device setting (focus_mode, mute_mic, unmute_mic, reset_view, clipboard_copy)."""
    allowed = {"focus_mode", "mute_mic", "unmute_mic", "reset_view", "clipboard_copy"}
    if setting not in allowed:
        return {"error": f"Unsupported setting '{setting}'."}

    clean_val = sanitize_plain_text(value, 1000)
    action_type = (
        "clipboard_copy"
        if setting == "clipboard_copy"
        else ("focus_mode" if setting == "focus_mode" else "device_setting")
    )
    cmd = {
        "id": f"cmd_{secrets.token_hex(6)}",
        "actionType": action_type,
        "targetDevice": target_device,
        "target": setting,
        "payloadSummary": f"{setting}: {clean_val}" if clean_val else setting,
    }
    dispatched = await _dispatch_command(cmd)
    return {"dispatched": True, "command": dispatched}
