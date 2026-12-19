from __future__ import annotations

import logging
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from backend.core.sanitizer import sanitize_plain_text
from backend.core.security import assert_owner

logger = logging.getLogger("doom.firestore")
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _resolve_env(explicit_env: str | None = None) -> str:
    if explicit_env:
        return explicit_env.strip().lower()
    try:
        from backend.config import get_settings

        return get_settings().env
    except Exception:
        return os.getenv("ENV", "development").strip().lower()


def _resolve_firebase_ids() -> tuple[str, str]:
    try:
        from backend.config import get_settings

        cfg = get_settings()
        return cfg.firebase_project_id, cfg.firestore_database_id
    except Exception:
        return (
            os.getenv("FIREBASE_PROJECT_ID", "gen-lang-client-0058566544").strip(),
            os.getenv(
                "FIRESTORE_DATABASE_ID",
                "ai-studio-26b0fd32-f0da-428e-b44e-da6a2599e8fe",
            ).strip(),
        )


@dataclass
class MemoryRecord:
    id: str
    user_id: str
    title: str
    content: str
    category: str = "fact"
    source: str = "voice_session"
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "userId": self.user_id,
            "title": self.title,
            "content": self.content,
            "category": self.category,
            "source": self.source,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


class FirestoreRepository:
    """
    Per-user Cloud Firestore repository bound to the configured project and database ID.
    In-memory fallback is permitted ONLY when ENV == 'test'. In production (and non-test),
    missing or failing Firestore initialization fails fast.
    """

    def __init__(self, env: str | None = None, client: Any = None) -> None:
        self._explicit_env = env
        self._client: Any = client
        self._init_attempted: bool = client is not None
        self._inmemory_memories: dict[str, dict[str, MemoryRecord]] = {}
        self._inmemory_contacts: dict[str, dict[str, dict[str, Any]]] = {}
        self._inmemory_reminders: dict[str, dict[str, dict[str, Any]]] = {}
        self._inmemory_commands: dict[str, list[dict[str, Any]]] = {}
        self._inmemory_conversations: dict[str, list[dict[str, Any]]] = {}

    @property
    def env(self) -> str:
        return _resolve_env(self._explicit_env)

    def startup_check(self) -> None:
        """Fail fast at startup when running outside test mode if Firestore is unavailable."""
        if self.env == "test":
            return
        self._get_client()

    def _get_client(self) -> Any:
        if self._init_attempted:
            return self._client
        self._init_attempted = True

        if self.env == "test":
            return None

        # In development mode, check if credentials exist before letting google-auth hang on metadata server
        if self.env == "development":
            from pathlib import Path
            app_creds = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
            gcloud_path = (
                Path(os.getenv("APPDATA", "")) / "gcloud" / "application_default_credentials.json"
                if os.name == "nt"
                else Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
            )
            if not app_creds and not gcloud_path.exists():
                logger.info("No local Google Cloud credentials found in development. Operating with in-memory repository.")
                return None

        project_id, database_id = _resolve_firebase_ids()
        try:
            from google.cloud import firestore

            self._client = firestore.Client(
                project=project_id,
                database=database_id,
            )
            return self._client
        except Exception as exc:
            if self.env == "production":
                raise RuntimeError(
                    f"Cloud Firestore initialization failed in ENV={self.env}: {type(exc).__name__}"
                ) from exc
            logger.warning(
                "Cloud Firestore client unavailable in %s (%s). Operating with in-memory repository for development.",
                self.env,
                type(exc).__name__,
            )
            return None

    def _assert_uid(self, uid: str) -> str:
        cleaned = (uid or "").strip()
        if not _SAFE_ID_RE.match(cleaned):
            raise ValueError("Invalid user identifier.")
        return cleaned

    def _assert_doc_id(self, doc_id: str, label: str = "document") -> str:
        cleaned = (doc_id or "").strip()
        if not _SAFE_ID_RE.match(cleaned):
            raise ValueError(f"Invalid {label} ID.")
        return cleaned

    # ── Memories ────────────────────────────────────────────────────────────────

    def save_memory(
        self,
        uid: str,
        title: str,
        content: str,
        category: str = "fact",
        source: str = "voice_session",
    ) -> MemoryRecord:
        owner = self._assert_uid(uid)
        safe_category = (
            category
            if category in {"fact", "preference", "file_note", "research"}
            else "fact"
        )
        record = MemoryRecord(
            id=_new_id("mem"),
            user_id=owner,
            title=sanitize_plain_text(title, 200) or "User Fact",
            content=sanitize_plain_text(content, 8000),
            category=safe_category,
            source=sanitize_plain_text(source, 300) or "voice_session",
        )
        if not record.content:
            raise ValueError("Memory content cannot be empty.")

        client = self._get_client()
        if client is not None:
            from google.cloud import firestore

            (
                client.collection("users")
                .document(owner)
                .collection("memories")
                .document(record.id)
                .set(
                    {
                        "id": record.id,
                        "userId": owner,
                        "title": record.title,
                        "content": record.content,
                        "category": record.category,
                        "source": record.source,
                        "createdAt": firestore.SERVER_TIMESTAMP,
                        "updatedAt": firestore.SERVER_TIMESTAMP,
                    }
                )
            )
        else:
            self._inmemory_memories.setdefault(owner, {})[record.id] = record

        return record

    def list_memories(self, uid: str, limit: int = 50) -> list[MemoryRecord]:
        owner = self._assert_uid(uid)
        bounded = max(1, min(limit, 100))
        client = self._get_client()

        if client is not None:
            docs = (
                client.collection("users")
                .document(owner)
                .collection("memories")
                .where("userId", "==", owner)
                .limit(bounded)
                .stream()
            )
            items: list[MemoryRecord] = []
            for snap in docs:
                data = snap.to_dict() or {}
                assert_owner(owner, str(data.get("userId") or owner))
                items.append(
                    MemoryRecord(
                        id=str(data.get("id") or snap.id),
                        user_id=owner,
                        title=str(data.get("title") or "Memory"),
                        content=str(data.get("content") or ""),
                        category=str(data.get("category") or "fact"),
                        source=str(data.get("source") or "voice_session"),
                        created_at=str(data.get("createdAt") or ""),
                        updated_at=str(data.get("updatedAt") or ""),
                    )
                )
            return items

        records = list(self._inmemory_memories.get(owner, {}).values())
        return list(reversed(records))[:bounded]

    def search_memories(self, uid: str, query: str, limit: int = 10) -> list[MemoryRecord]:
        owner = self._assert_uid(uid)
        q = (query or "").strip().lower()
        all_items = self.list_memories(owner, limit=100)
        if not q:
            return all_items[:limit]
        tokens = [t for t in q.split() if t]
        scored: list[tuple[int, MemoryRecord]] = []
        for item in all_items:
            haystack = f"{item.title} {item.content} {item.category}".lower()
            score = sum(1 for tok in tokens if tok in haystack)
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [pair[1] for pair in scored[:limit]]

    def delete_memory(self, uid: str, memory_id: str) -> bool:
        owner = self._assert_uid(uid)
        safe_id = self._assert_doc_id(memory_id, "memory")

        client = self._get_client()
        if client is not None:
            ref = (
                client.collection("users")
                .document(owner)
                .collection("memories")
                .document(safe_id)
            )
            snap = ref.get()
            if not snap.exists:
                return False
            data = snap.to_dict() or {}
            assert_owner(owner, str(data.get("userId") or ""))
            ref.delete()
            return True

        return self._inmemory_memories.get(owner, {}).pop(safe_id, None) is not None

    # ── Contacts ────────────────────────────────────────────────────────────────

    def save_contact(
        self,
        uid: str,
        name: str,
        relationship: str = "",
        phone: str = "",
        email: str = "",
        source: str = "manual",
    ) -> dict[str, Any]:
        owner = self._assert_uid(uid)
        contact_id = _new_id("ctc")
        now_iso = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = {
            "id": contact_id,
            "userId": owner,
            "name": sanitize_plain_text(name, 120) or "Contact",
            "source": "gmail" if source == "gmail" else "manual",
            "createdAt": now_iso,
            "updatedAt": now_iso,
        }
        clean_rel = sanitize_plain_text(relationship, 80)
        if clean_rel:
            record["relationship"] = clean_rel
        clean_phone = sanitize_plain_text(phone, 40)
        if clean_phone:
            record["phone"] = clean_phone
        clean_email = sanitize_plain_text(email, 254).lower()
        if clean_email:
            record["email"] = clean_email

        client = self._get_client()
        if client is not None:
            from google.cloud import firestore

            db_payload = {
                **record,
                "createdAt": firestore.SERVER_TIMESTAMP,
                "updatedAt": firestore.SERVER_TIMESTAMP,
            }
            (
                client.collection("users")
                .document(owner)
                .collection("contacts")
                .document(contact_id)
                .set(db_payload)
            )
        else:
            self._inmemory_contacts.setdefault(owner, {})[contact_id] = record
        return record

    def list_contacts(self, uid: str, limit: int = 100) -> list[dict[str, Any]]:
        owner = self._assert_uid(uid)
        bounded = max(1, min(limit, 200))
        client = self._get_client()
        if client is not None:
            docs = (
                client.collection("users")
                .document(owner)
                .collection("contacts")
                .where("userId", "==", owner)
                .limit(bounded)
                .stream()
            )
            results: list[dict[str, Any]] = []
            for snap in docs:
                data = snap.to_dict() or {}
                assert_owner(owner, str(data.get("userId") or owner))
                results.append(
                    {
                        "id": str(data.get("id") or snap.id),
                        "userId": owner,
                        "name": str(data.get("name") or "Contact"),
                        **(
                            {"relationship": str(data["relationship"])}
                            if data.get("relationship")
                            else {}
                        ),
                        **({"phone": str(data["phone"])} if data.get("phone") else {}),
                        **({"email": str(data["email"])} if data.get("email") else {}),
                        "source": str(data.get("source") or "manual"),
                    }
                )
            return results
        return list(self._inmemory_contacts.get(owner, {}).values())[:bounded]

    def find_contacts(self, uid: str, query: str) -> list[dict[str, Any]]:
        owner = self._assert_uid(uid)
        q = (query or "").strip().lower()
        contacts = self.list_contacts(owner, limit=200)
        if not q:
            return contacts[:10]
        matches: list[dict[str, Any]] = []
        for c in contacts:
            hay = (
                f"{c.get('name', '')} {c.get('relationship', '')} "
                f"{c.get('phone', '')} {c.get('email', '')}"
            ).lower()
            if q in hay:
                matches.append(c)
        return matches[:10]

    def delete_contact(self, uid: str, contact_id: str) -> bool:
        owner = self._assert_uid(uid)
        safe_id = self._assert_doc_id(contact_id, "contact")
        client = self._get_client()
        if client is not None:
            ref = (
                client.collection("users")
                .document(owner)
                .collection("contacts")
                .document(safe_id)
            )
            snap = ref.get()
            if not snap.exists:
                return False
            data = snap.to_dict() or {}
            assert_owner(owner, str(data.get("userId") or ""))
            ref.delete()
            return True
        return self._inmemory_contacts.get(owner, {}).pop(safe_id, None) is not None

    # ── Reminders ───────────────────────────────────────────────────────────────

    def save_reminder(
        self,
        uid: str,
        label: str,
        kind: str = "reminder",
        scheduled_at_iso: str = "",
    ) -> dict[str, Any]:
        owner = self._assert_uid(uid)
        rem_id = _new_id("rem")
        now_iso = datetime.now(timezone.utc).isoformat()
        safe_kind = kind if kind in {"reminder", "alarm", "timer"} else "reminder"
        record: dict[str, Any] = {
            "id": rem_id,
            "userId": owner,
            "label": sanitize_plain_text(label, 200) or "DOOM Reminder",
            "kind": safe_kind,
            "status": "pending",
            "createdAt": now_iso,
            "updatedAt": now_iso,
        }
        if scheduled_at_iso:
            record["scheduledAtIso"] = sanitize_plain_text(scheduled_at_iso, 64)

        client = self._get_client()
        if client is not None:
            from google.cloud import firestore

            (
                client.collection("users")
                .document(owner)
                .collection("reminders")
                .document(rem_id)
                .set(
                    {
                        **record,
                        "createdAt": firestore.SERVER_TIMESTAMP,
                        "updatedAt": firestore.SERVER_TIMESTAMP,
                    }
                )
            )
        else:
            self._inmemory_reminders.setdefault(owner, {})[rem_id] = record
        return record

    def list_reminders(self, uid: str, limit: int = 25) -> list[dict[str, Any]]:
        owner = self._assert_uid(uid)
        bounded = max(1, min(limit, 100))
        client = self._get_client()
        if client is not None:
            docs = (
                client.collection("users")
                .document(owner)
                .collection("reminders")
                .where("userId", "==", owner)
                .limit(bounded)
                .stream()
            )
            items: list[dict[str, Any]] = []
            for snap in docs:
                data = snap.to_dict() or {}
                assert_owner(owner, str(data.get("userId") or owner))
                items.append(
                    {
                        "id": str(data.get("id") or snap.id),
                        "userId": owner,
                        "label": str(data.get("label") or "Reminder"),
                        "kind": str(data.get("kind") or "reminder"),
                        "status": str(data.get("status") or "pending"),
                        **(
                            {"scheduledAtIso": str(data["scheduledAtIso"])}
                            if data.get("scheduledAtIso")
                            else {}
                        ),
                    }
                )
            return items
        return list(self._inmemory_reminders.get(owner, {}).values())[:bounded]

    # ── Conversations & Device Commands ─────────────────────────────────────────

    def append_conversation_turn(
        self,
        uid: str,
        role: str,
        agent: str,
        text: str,
        sources: list[str] | None = None,
    ) -> str:
        owner = self._assert_uid(uid)
        turn_id = _new_id("turn")
        safe_role = role if role in {"user", "assistant", "tool"} else "assistant"
        safe_agent = (
            agent
            if agent in {"orchestrator", "workspace", "research", "memory", "device"}
            else "orchestrator"
        )
        safe_text = sanitize_plain_text(text, 16000) or "..."
        payload: dict[str, Any] = {
            "id": turn_id,
            "userId": owner,
            "role": safe_role,
            "agent": safe_agent,
            "text": safe_text,
        }
        if sources:
            payload["sources"] = [sanitize_plain_text(s, 1024) for s in sources[:10]]

        client = self._get_client()
        if client is not None:
            from google.cloud import firestore

            (
                client.collection("users")
                .document(owner)
                .collection("conversations")
                .document(turn_id)
                .set({**payload, "createdAt": firestore.SERVER_TIMESTAMP})
            )
        else:
            self._inmemory_conversations.setdefault(owner, []).append(payload)
        return turn_id

    def queue_device_command(self, uid: str, command: dict[str, Any]) -> dict[str, Any]:
        owner = self._assert_uid(uid)
        cmd_id = self._assert_doc_id(str(command.get("id") or _new_id("cmd")), "command")
        payload: dict[str, Any] = {
            "id": cmd_id,
            "userId": owner,
            "actionType": command["actionType"],
            "targetDevice": command.get("targetDevice", "active"),
            "target": sanitize_plain_text(command.get("target", "action"), 500) or "action",
            "payloadSummary": sanitize_plain_text(command.get("payloadSummary", ""), 1000) or "DOOM action",
            "status": "queued",
        }
        if command.get("deepLinkUri"):
            payload["deepLinkUri"] = str(command["deepLinkUri"])[:1000]
        if command.get("scheduledAtIso"):
            payload["scheduledAtIso"] = str(command["scheduledAtIso"])[:64]

        client = self._get_client()
        if client is not None:
            from google.cloud import firestore

            (
                client.collection("users")
                .document(owner)
                .collection("deviceCommands")
                .document(cmd_id)
                .set(
                    {
                        **payload,
                        "createdAt": firestore.SERVER_TIMESTAMP,
                        "updatedAt": firestore.SERVER_TIMESTAMP,
                    }
                )
            )
        else:
            self._inmemory_commands.setdefault(owner, []).append(payload)

        return payload


repository = FirestoreRepository()
