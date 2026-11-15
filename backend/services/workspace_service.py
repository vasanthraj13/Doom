from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any

from backend.core.sanitizer import redact_sensitive_text, sanitize_plain_text

logger = logging.getLogger("doom.workspace")


class WorkspaceServiceError(Exception):
    """Sanitized Google Workspace API error."""

    def __init__(self, status_code: int, message: str, code: str = "UPSTREAM_WORKSPACE_ERROR") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


def _build_google_service(service_name: str, version: str, access_token: str) -> Any:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(token=access_token)
    return build(service_name, version, credentials=creds, cache_discovery=False)


def _handle_google_api_error(exc: Exception, service_label: str) -> WorkspaceServiceError:
    status_code = 502
    try:
        from googleapiclient.errors import HttpError

        if isinstance(exc, HttpError):
            status_code = int(getattr(exc.resp, "status", 502) or 502)
    except ImportError:
        pass

    if status_code in (401, 403):
        return WorkspaceServiceError(
            status_code,
            f"Google {service_label} authorization expired or missing permission. Please reconnect Google Workspace.",
            "WORKSPACE_AUTH_ERROR",
        )
    if status_code == 404:
        return WorkspaceServiceError(404, f"Requested {service_label} resource was not found.", "NOT_FOUND")
    logger.warning("Google %s API error: %s", service_label, redact_sensitive_text(str(exc)))
    return WorkspaceServiceError(502, f"Google {service_label} request failed ({status_code}).", "UPSTREAM_WORKSPACE_ERROR")


def _decode_b64url(data: str | None) -> str:
    if not data:
        return ""
    padded = data + "=" * ((4 - len(data) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_gmail_body(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return _decode_b64url(payload["body"]["data"])
    for part in payload.get("parts") or []:
        if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            return _decode_b64url(part["body"]["data"])
    for part in payload.get("parts") or []:
        if part.get("body", {}).get("data"):
            return _decode_b64url(part["body"]["data"])
        nested = _extract_gmail_body(part)
        if nested:
            return nested
    if payload.get("body", {}).get("data"):
        return _decode_b64url(payload["body"]["data"])
    return ""


async def list_gmail_messages(
    access_token: str,
    query: str = "",
    max_results: int = 8,
) -> dict[str, Any]:
    bounded = max(1, min(max_results, 20))
    safe_q = sanitize_plain_text(query, 300)

    def _run() -> dict[str, Any]:
        service = _build_google_service("gmail", "v1", access_token)
        list_kwargs: dict[str, Any] = {"userId": "me", "maxResults": bounded}
        if safe_q:
            list_kwargs["q"] = safe_q
        listing = service.users().messages().list(**list_kwargs).execute()
        messages_out: list[dict[str, Any]] = []
        for ref in (listing.get("messages") or [])[:bounded]:
            msg_id = ref.get("id")
            if not msg_id:
                continue
            detail = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=msg_id,
                    format="metadata",
                    metadataHeaders=["From", "Subject", "Date"],
                )
                .execute()
            )
            headers = {
                str(h.get("name", "")).lower(): str(h.get("value", ""))
                for h in detail.get("payload", {}).get("headers", [])
            }
            messages_out.append(
                {
                    "id": str(detail.get("id", msg_id)),
                    "from": sanitize_plain_text(headers.get("from", "Unknown sender"), 200),
                    "subject": sanitize_plain_text(headers.get("subject", "(No subject)"), 240),
                    "date": sanitize_plain_text(headers.get("date", ""), 120),
                    "snippet": sanitize_plain_text(detail.get("snippet", ""), 400),
                }
            )
        return {"messages": messages_out}

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Gmail") from exc


async def read_gmail_message(access_token: str, message_id: str) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        service = _build_google_service("gmail", "v1", access_token)
        msg = service.users().messages().get(userId="me", id=message_id.strip(), format="full").execute()
        headers = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in msg.get("payload", {}).get("headers", [])
        }
        raw_body = _extract_gmail_body(msg.get("payload")) or str(msg.get("snippet", ""))
        return {
            "id": str(msg.get("id", message_id)),
            "from": sanitize_plain_text(headers.get("from", "Unknown sender"), 200),
            "to": sanitize_plain_text(headers.get("to", ""), 200),
            "subject": sanitize_plain_text(headers.get("subject", "(No subject)"), 240),
            "date": sanitize_plain_text(headers.get("date", ""), 120),
            "body": sanitize_plain_text(raw_body, 4000),
        }

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Gmail") from exc


async def create_gmail_draft(
    access_token: str,
    to: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    safe_to = re.sub(r"[\r\n]", "", to.strip())[:254]
    safe_subject = re.sub(r"[\r\n]", " ", subject.strip())[:200]
    safe_body = body.strip()[:10_000]

    def _run() -> dict[str, Any]:
        service = _build_google_service("gmail", "v1", access_token)
        mime = EmailMessage()
        mime["To"] = safe_to
        mime["Subject"] = safe_subject
        mime.set_content(safe_body)
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")
        draft = service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
        return {
            "draftId": draft.get("id"),
            "messageId": draft.get("message", {}).get("id"),
            "to": safe_to,
            "subject": safe_subject,
        }

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Gmail") from exc


async def search_gmail_contacts(
    access_token: str,
    query: str,
) -> list[dict[str, Any]]:
    listed = await list_gmail_messages(access_token, query=query, max_results=5)
    needle = query.strip().lower()
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    email_re = re.compile(r"([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})")
    phone_re = re.compile(r"(?:\+?\d[\d\s().-]{7,}\d)")

    for item in listed.get("messages", []):
        from_hdr = item.get("from", "")
        email_match = email_re.search(from_hdr)
        display_name = re.sub(r"<[^>]+>|[\"']", "", from_hdr).strip()
        phone_match = phone_re.search(item.get("snippet", ""))
        phone = phone_match.group(0).strip() if phone_match else ""
        if not phone:
            try:
                full = await read_gmail_message(access_token, item["id"])
                body_match = phone_re.search(full.get("body", ""))
                if body_match:
                    phone = body_match.group(0).strip()
            except Exception:
                pass
        email = email_match.group(1).lower() if email_match else ""
        hay = f"{display_name} {email} {item.get('snippet', '')}".lower()
        if needle and needle not in hay:
            continue
        dedupe = f"{email}|{phone}|{display_name.lower()}"
        if dedupe in seen:
            continue
        seen.add(dedupe)
        entry: dict[str, Any] = {
            "name": sanitize_plain_text(display_name or query, 120),
            "source": "gmail",
        }
        if email:
            entry["email"] = email
        if phone:
            entry["phone"] = sanitize_plain_text(phone, 40)
        results.append(entry)
    return results


async def list_calendar_events(
    access_token: str,
    time_min: str | None = None,
    time_max: str | None = None,
    max_results: int = 10,
) -> dict[str, Any]:
    bounded = max(1, min(max_results, 25))
    effective_min = time_min or datetime.now(timezone.utc).isoformat()

    def _run() -> dict[str, Any]:
        service = _build_google_service("calendar", "v3", access_token)
        kwargs: dict[str, Any] = {
            "calendarId": "primary",
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": bounded,
            "timeMin": effective_min,
        }
        if time_max:
            kwargs["timeMax"] = time_max
        resp = service.events().list(**kwargs).execute()
        events_out: list[dict[str, Any]] = []
        for ev in resp.get("items") or []:
            events_out.append(
                {
                    "id": str(ev.get("id", "")),
                    "summary": sanitize_plain_text(ev.get("summary") or "(Untitled event)", 200),
                    "location": sanitize_plain_text(ev.get("location") or "", 200),
                    "start": ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or "",
                    "end": ev.get("end", {}).get("dateTime") or ev.get("end", {}).get("date") or "",
                }
            )
        return {"events": events_out}

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Calendar") from exc


async def create_calendar_event(
    access_token: str,
    summary: str,
    start_iso: str,
    end_iso: str,
    description: str = "",
    location: str = "",
    attendees: list[str] | None = None,
) -> dict[str, Any]:
    clean_attendees = [a.strip().lower() for a in (attendees or []) if a.strip() and "@" in a]

    def _run() -> dict[str, Any]:
        service = _build_google_service("calendar", "v3", access_token)
        body: dict[str, Any] = {
            "summary": sanitize_plain_text(summary, 200),
            "description": sanitize_plain_text(description, 4000),
            "location": sanitize_plain_text(location, 300),
            "start": {"dateTime": start_iso},
            "end": {"dateTime": end_iso},
        }
        if clean_attendees:
            body["attendees"] = [{"email": email} for email in clean_attendees]
        kwargs: dict[str, Any] = {"calendarId": "primary", "body": body}
        if clean_attendees:
            kwargs["sendUpdates"] = "all"
        created = service.events().insert(**kwargs).execute()
        return {
            "id": created.get("id"),
            "summary": sanitize_plain_text(created.get("summary") or summary, 200),
            "start": created.get("start", {}).get("dateTime") or start_iso,
            "end": created.get("end", {}).get("dateTime") or end_iso,
            "attendees": clean_attendees,
            "htmlLink": created.get("htmlLink"),
        }

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Calendar") from exc


async def search_drive_files(
    access_token: str,
    query: str = "",
    page_size: int = 10,
) -> dict[str, Any]:
    bounded = max(1, min(page_size, 25))
    escaped = query.replace("\\", "\\\\").replace("'", "\\'").strip()[:200]
    drive_q = f"trashed = false and name contains '{escaped}'" if escaped else "trashed = false"

    def _run() -> dict[str, Any]:
        service = _build_google_service("drive", "v3", access_token)
        resp = (
            service.files()
            .list(
                q=drive_q,
                pageSize=bounded,
                fields="files(id,name,mimeType,modifiedTime,webViewLink)",
            )
            .execute()
        )
        return {
            "files": [
                {
                    "id": str(f.get("id", "")),
                    "name": sanitize_plain_text(f.get("name", ""), 200),
                    "mimeType": str(f.get("mimeType", "")),
                    "modifiedTime": str(f.get("modifiedTime", "")),
                    "webViewLink": f.get("webViewLink"),
                }
                for f in (resp.get("files") or [])
            ]
        }

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Drive") from exc


async def read_google_doc(access_token: str, document_id: str) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        service = _build_google_service("docs", "v1", access_token)
        doc = service.documents().get(documentId=document_id.strip()).execute()
        chunks: list[str] = []
        for block in doc.get("body", {}).get("content", []):
            for el in block.get("paragraph", {}).get("elements", []):
                text_val = el.get("textRun", {}).get("content")
                if text_val:
                    chunks.append(text_val)
        return {
            "documentId": str(doc.get("documentId", document_id)),
            "title": sanitize_plain_text(doc.get("title") or "Untitled Document", 200),
            "content": sanitize_plain_text("".join(chunks), 6000),
        }

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Docs") from exc


async def create_drive_note(
    access_token: str,
    title: str,
    content: str,
) -> dict[str, Any]:
    safe_title = sanitize_plain_text(title, 180) or "DOOM Note"
    safe_content = content.strip()[:40_000]

    def _run() -> dict[str, Any]:
        from googleapiclient.http import MediaIoBaseUpload

        service = _build_google_service("drive", "v3", access_token)
        media = MediaIoBaseUpload(
            io.BytesIO(safe_content.encode("utf-8")),
            mimetype="text/plain",
            resumable=False,
        )
        created = (
            service.files()
            .create(
                body={"name": safe_title, "mimeType": "text/plain"},
                media_body=media,
                fields="id,name,webViewLink",
            )
            .execute()
        )
        return {
            "id": str(created.get("id", "")),
            "name": sanitize_plain_text(created.get("name") or safe_title, 180),
            "webViewLink": created.get("webViewLink"),
        }

    try:
        return await asyncio.to_thread(_run)
    except WorkspaceServiceError:
        raise
    except Exception as exc:
        raise _handle_google_api_error(exc, "Drive") from exc
