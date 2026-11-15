from __future__ import annotations

import base64
import binascii
import re
from typing import Annotated, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from backend.core.sanitizer import sanitize_plain_text

_GOOGLE_RESOURCE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,128}$")
_SAFE_DOC_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

MAX_AUDIO_BASE64_BYTES = 262_144
MAX_IMAGE_BASE64_BYTES = 2_097_152


def _decode_strict_base64(value: str, max_b64_chars: int, field_name: str) -> str:
    raw = (value or "").strip()
    if not raw:
        raise ValueError(f"{field_name} cannot be empty.")
    if len(raw) > max_b64_chars:
        raise ValueError(f"{field_name} exceeds maximum allowed size ({max_b64_chars} bytes).")
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{field_name} contains malformed base64 data.") from exc
    if not decoded:
        raise ValueError(f"{field_name} decoded to empty bytes.")
    return raw


class GmailDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to: str = Field(min_length=3, max_length=254)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)

    @field_validator("to")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        cleaned = v.strip()
        if not _EMAIL_RE.match(cleaned):
            raise ValueError("Invalid recipient email address.")
        return cleaned

    @field_validator("subject", "body")
    @classmethod
    def _strip_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be empty.")
        return cleaned


class CalendarEventCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=200)
    startIso: str = Field(min_length=10, max_length=80)
    endIso: str = Field(min_length=10, max_length=80)
    description: str = Field(default="", max_length=4000)
    location: str = Field(default="", max_length=300)
    attendees: list[str] = Field(default_factory=list, max_length=15)

    @field_validator("attendees")
    @classmethod
    def _validate_attendees(cls, items: list[str]) -> list[str]:
        out: list[str] = []
        for item in items:
            cleaned = item.strip()
            if not _EMAIL_RE.match(cleaned):
                raise ValueError(f"Invalid attendee email: {cleaned}")
            out.append(cleaned)
        return out


class DriveNoteCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=180)
    content: str = Field(min_length=1, max_length=40_000)


class CreateContactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    relationship: str = Field(default="", max_length=80)
    phone: str = Field(default="", max_length=40)
    email: str = Field(default="", max_length=254)
    source: Literal["manual", "gmail"] = "manual"

    @field_validator("email")
    @classmethod
    def _validate_optional_email(cls, v: str) -> str:
        cleaned = v.strip()
        if cleaned and not _EMAIL_RE.match(cleaned):
            raise ValueError("Invalid contact email address.")
        return cleaned


class CreateMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    category: Literal["fact", "preference", "file_note", "research"] = "fact"
    source: str = Field(default="web_app", max_length=300)


class ContactSnapshotItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=120)
    relationship: str | None = Field(default=None, max_length=80)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=254)
    source: Literal["manual", "gmail"] = "manual"


class MemorySnapshotItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    category: Literal["fact", "preference", "file_note", "research"] = "fact"
    source: str = Field(default="memory_agent", max_length=300)


class WsInitFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["init"]
    idToken: str = Field(min_length=10, max_length=8192)
    workspaceToken: str | None = Field(default=None, max_length=4096)
    voiceName: Literal["Zephyr", "Puck", "Charon", "Kore", "Fenrir"] = "Zephyr"
    thinkingMode: Literal["standard", "extended"] = "standard"
    deviceType: str = Field(default="laptop", max_length=40)
    timezone: str = Field(default="Asia/Kolkata", max_length=80)
    utcOffsetMinutes: int = Field(default=330, ge=-840, le=840)
    city: str = Field(default="", max_length=120)
    contacts: list[ContactSnapshotItem] = Field(default_factory=list, max_length=200)
    memories: list[MemorySnapshotItem] = Field(default_factory=list, max_length=150)
    initialPrompt: str | None = Field(default=None, max_length=1000)


class WsAudioFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["audio"]
    audio: str | None = Field(default=None, max_length=MAX_AUDIO_BASE64_BYTES)
    data: str | None = Field(default=None, max_length=MAX_AUDIO_BASE64_BYTES)

    @model_validator(mode="after")
    def _validate_audio_b64(self) -> "WsAudioFrame":
        payload = self.audio or self.data
        if not payload:
            raise ValueError("audio frame requires non-empty 'audio' base64 payload.")
        validated = _decode_strict_base64(payload, MAX_AUDIO_BASE64_BYTES, "audio")
        self.audio = validated
        return self


class WsVisionFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["vision_frame"]
    image: str = Field(min_length=8, max_length=MAX_IMAGE_BASE64_BYTES)

    @field_validator("image")
    @classmethod
    def _validate_image_b64(cls, v: str) -> str:
        return _decode_strict_base64(v, MAX_IMAGE_BASE64_BYTES, "image")


class WsTextFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["text"]
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def _clean_text(cls, v: str) -> str:
        cleaned = sanitize_plain_text(v, max_length=4000)
        if not cleaned:
            raise ValueError("text cannot be empty.")
        return cleaned


class WsWorkspaceTokenFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["workspace_token"]
    workspaceToken: str = Field(min_length=10, max_length=4096)


class WsConfirmActionResultFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["confirm_action_result"]
    callId: str = Field(min_length=1, max_length=128)
    approved: bool


class WsContactsSyncFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["contacts_sync"]
    contacts: list[ContactSnapshotItem] = Field(default_factory=list, max_length=200)


class WsMemoriesSyncFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["memories_sync"]
    memories: list[MemorySnapshotItem] = Field(default_factory=list, max_length=150)


class WsAudioStreamEndFrame(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["audio_stream_end"]


WsClientFrame = Annotated[
    Union[
        WsInitFrame,
        WsAudioFrame,
        WsVisionFrame,
        WsTextFrame,
        WsWorkspaceTokenFrame,
        WsConfirmActionResultFrame,
        WsContactsSyncFrame,
        WsMemoriesSyncFrame,
        WsAudioStreamEndFrame,
    ],
    Field(discriminator="type"),
]

WsClientFrameAdapter: TypeAdapter[WsClientFrame] = TypeAdapter(WsClientFrame)


def validate_google_resource_id(resource_id: str) -> str:
    cleaned = (resource_id or "").strip()
    if not _GOOGLE_RESOURCE_ID_RE.match(cleaned):
        raise ValueError("Invalid Google resource identifier.")
    return cleaned


def validate_doc_id(doc_id: str) -> str:
    cleaned = (doc_id or "").strip()
    if not _SAFE_DOC_ID_RE.match(cleaned):
        raise ValueError("Invalid document identifier.")
    return cleaned
