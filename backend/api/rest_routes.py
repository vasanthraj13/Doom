from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from backend.config import get_settings
from backend.core.schemas import (
    CalendarEventCreateRequest,
    CreateContactRequest,
    CreateMemoryRequest,
    DriveNoteCreateRequest,
    GmailDraftRequest,
    validate_doc_id,
    validate_google_resource_id,
)
from backend.core.security import (
    AuthenticatedUser,
    AuthError,
    RateLimitExceeded,
    extract_bearer_token,
    rate_limiter,
    validate_workspace_token,
    verify_firebase_token,
)
from backend.db.firestore import repository
from backend.services import (
    briefing_service,
    contacts_service,
    local_places_service,
    memory_service,
    workspace_service,
)

router = APIRouter()


def get_current_user(
    authorization: str | None = Header(default=None),
    x_firebase_token: str | None = Header(default=None),
) -> AuthenticatedUser:
    token = extract_bearer_token(authorization) or (x_firebase_token or "").strip() or None
    if not token:
        raise HTTPException(
            status_code=401,
            detail={"error": "Bearer token required.", "code": "UNAUTHORIZED"},
        )
    settings = get_settings()
    try:
        user = verify_firebase_token(token)
        rate_limiter.check(
            user.uid,
            bucket="http",
            limit=settings.rate_limit_http_per_minute,
            window_seconds=60.0,
        )
        return user
    except AuthError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.message, "code": exc.code},
        ) from exc
    except RateLimitExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail={"error": str(exc), "code": "RATE_LIMITED"},
        ) from exc


def get_workspace_token(
    x_workspace_token: str | None = Header(default=None),
) -> str:
    try:
        return validate_workspace_token(x_firebase_token_or_ws=x_workspace_token)  # type: ignore[call-arg]
    except TypeError:
        try:
            return validate_workspace_token(x_workspace_token)
        except AuthError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"error": exc.message, "code": exc.code},
            ) from exc
    except AuthError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.message, "code": exc.code},
        ) from exc


@router.get("/health")
@router.get("/api/health")
async def health_check() -> dict[str, Any]:
    settings = get_settings()
    return {
        "ok": True,
        "service": "doom-assistant",
        "env": settings.env,
        "projectId": settings.firebase_project_id,
        "databaseId": settings.firestore_database_id,
    }


# ── Google Workspace REST Endpoints ─────────────────────────────────────────────


@router.get("/api/workspace/gmail/messages")
async def api_list_gmail_messages(
    query: str = Query(default="", max_length=300),
    maxResults: int = Query(default=8, ge=1, le=20),
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    result = await workspace_service.list_gmail_messages(
        workspace_token, query=query, max_results=maxResults
    )
    return {"uid": user.uid, **result}


@router.get("/api/workspace/gmail/messages/{message_id}")
async def api_read_gmail_message(
    message_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    try:
        safe_id = validate_google_resource_id(message_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": str(exc), "code": "VALIDATION_ERROR"}) from exc
    msg = await workspace_service.read_gmail_message(workspace_token, safe_id)
    return {"uid": user.uid, "message": msg}


@router.post("/api/workspace/gmail/drafts", status_code=201)
async def api_create_gmail_draft(
    body: GmailDraftRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    draft = await workspace_service.create_gmail_draft(
        workspace_token, to=body.to, subject=body.subject, body=body.body
    )
    return {"uid": user.uid, "draft": draft}


@router.get("/api/workspace/calendar/events")
async def api_list_calendar_events(
    timeMin: str | None = Query(default=None, max_length=80),
    timeMax: str | None = Query(default=None, max_length=80),
    maxResults: int = Query(default=10, ge=1, le=25),
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    result = await workspace_service.list_calendar_events(
        workspace_token, time_min=timeMin, time_max=timeMax, max_results=maxResults
    )
    return {"uid": user.uid, **result}


@router.post("/api/workspace/calendar/events", status_code=201)
async def api_create_calendar_event(
    body: CalendarEventCreateRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    event = await workspace_service.create_calendar_event(
        workspace_token,
        summary=body.summary,
        start_iso=body.startIso,
        end_iso=body.endIso,
        description=body.description,
        location=body.location,
        attendees=body.attendees,
    )
    return {"uid": user.uid, "event": event}


@router.get("/api/workspace/drive/files")
async def api_search_drive_files(
    query: str = Query(default="", max_length=200),
    pageSize: int = Query(default=10, ge=1, le=25),
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    result = await workspace_service.search_drive_files(
        workspace_token, query=query, page_size=pageSize
    )
    return {"uid": user.uid, **result}


@router.get("/api/workspace/docs/{document_id}")
async def api_read_google_doc(
    document_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    try:
        safe_id = validate_google_resource_id(document_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": str(exc), "code": "VALIDATION_ERROR"}) from exc
    doc = await workspace_service.read_google_doc(workspace_token, safe_id)
    return {"uid": user.uid, "document": doc}


@router.post("/api/workspace/drive/notes", status_code=201)
async def api_create_drive_note(
    body: DriveNoteCreateRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    workspace_token: str = Depends(get_workspace_token),
) -> dict[str, Any]:
    created = await workspace_service.create_drive_note(
        workspace_token, title=body.title, content=body.content
    )
    return {"uid": user.uid, "file": created}


# ── Contacts Endpoints ──────────────────────────────────────────────────────────


@router.get("/api/contacts")
async def api_list_contacts(
    q: str = Query(default="", max_length=120),
    user: AuthenticatedUser = Depends(get_current_user),
    x_workspace_token: str | None = Header(default=None),
) -> dict[str, Any]:
    if q.strip():
        items = await contacts_service.resolve_contact(
            user.uid,
            query=q,
            workspace_token=x_workspace_token,
            repo=repository,
        )
    else:
        items = contacts_service.list_contacts(user.uid, repo=repository)
    return {"uid": user.uid, "contacts": items}


@router.post("/api/contacts", status_code=201)
async def api_create_contact(
    body: CreateContactRequest,
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    contact = contacts_service.save_contact(
        uid=user.uid,
        name=body.name,
        relationship=body.relationship,
        phone=body.phone,
        email=body.email,
        source=body.source,
        repo=repository,
    )
    return {"uid": user.uid, "contact": contact}


@router.delete("/api/contacts/{contact_id}")
async def api_delete_contact(
    contact_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        safe_id = validate_doc_id(contact_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": str(exc), "code": "VALIDATION_ERROR"}) from exc
    deleted = contacts_service.delete_contact(user.uid, safe_id, repo=repository)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "Contact not found.", "code": "NOT_FOUND"})
    return {"deleted": True, "id": safe_id}


# ── Long-Term Memory Endpoints ──────────────────────────────────────────────────


@router.get("/api/memories")
async def api_list_memories(
    q: str = Query(default="", max_length=300),
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    items = (
        memory_service.recall_memories(user.uid, query=q, repo=repository)
        if q.strip()
        else memory_service.list_memories(user.uid, repo=repository)
    )
    return {"uid": user.uid, "memories": items}


@router.post("/api/memories", status_code=201)
async def api_create_memory(
    body: CreateMemoryRequest,
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    record = memory_service.remember_fact(
        uid=user.uid,
        title=body.title,
        content=body.content,
        category=body.category,
        source=body.source,
        repo=repository,
    )
    return {"uid": user.uid, "memory": record.to_dict()}


@router.delete("/api/memories/{memory_id}")
async def api_delete_memory(
    memory_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        safe_id = validate_doc_id(memory_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": str(exc), "code": "VALIDATION_ERROR"}) from exc
    deleted = memory_service.delete_memory(user.uid, safe_id, repo=repository)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "Memory not found.", "code": "NOT_FOUND"})
    return {"deleted": True, "id": safe_id}


# ── Proactive Briefing & Local Discovery Endpoints ──────────────────────────────


@router.get("/api/briefing/today")
async def api_daily_briefing(
    timezone: str = Query(default="Asia/Kolkata", max_length=80),
    utcOffsetMinutes: int = Query(default=330, ge=-840, le=840),
    city: str = Query(default="", max_length=120),
    user: AuthenticatedUser = Depends(get_current_user),
    x_workspace_token: str | None = Header(default=None),
) -> dict[str, Any]:
    briefing = await briefing_service.generate_daily_briefing(
        uid=user.uid,
        timezone_name=timezone,
        utc_offset_minutes=utcOffsetMinutes,
        city=city,
        workspace_token=x_workspace_token,
        repo=repository,
    )
    return {"uid": user.uid, "briefing": briefing}


@router.get("/api/places/search")
async def api_places_search(
    q: str = Query(min_length=1, max_length=200),
    city: str = Query(default="", max_length=120),
    openNow: bool = Query(default=False),
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    res = await local_places_service.search_local_places(
        query=q,
        city=city,
        open_now=openNow,
    )
    return {"uid": user.uid, **res}
