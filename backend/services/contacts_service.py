from __future__ import annotations

from typing import Any

from backend.db.firestore import FirestoreRepository, repository
from backend.services.workspace_service import search_gmail_contacts

_RELATION_ALIASES: dict[str, tuple[str, ...]] = {
    "mom": ("mom", "mother", "amma", "mummy", "ma"),
    "dad": ("dad", "father", "appa", "papa", "pa"),
    "wife": ("wife", "spouse", "partner"),
    "husband": ("husband", "spouse", "partner"),
    "brother": ("brother", "bro", "anna"),
    "sister": ("sister", "sis", "akka", "didi"),
    "boss": ("boss", "manager", "lead"),
    "doctor": ("doctor", "dr", "clinic", "physician"),
}


def _expand_query_terms(query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    terms = {q}
    for canonical, aliases in _RELATION_ALIASES.items():
        if q == canonical or q in aliases:
            terms.update(aliases)
            terms.add(canonical)
    return list(terms)


def save_contact(
    uid: str,
    name: str,
    relationship: str = "",
    phone: str = "",
    email: str = "",
    source: str = "manual",
    repo: FirestoreRepository = repository,
) -> dict[str, Any]:
    return repo.save_contact(
        uid=uid,
        name=name,
        relationship=relationship,
        phone=phone,
        email=email,
        source=source,
    )


def list_contacts(
    uid: str,
    repo: FirestoreRepository = repository,
) -> list[dict[str, Any]]:
    return repo.list_contacts(uid)


def delete_contact(
    uid: str,
    contact_id: str,
    repo: FirestoreRepository = repository,
) -> bool:
    return repo.delete_contact(uid, contact_id)


async def resolve_contact(
    uid: str,
    query: str,
    workspace_token: str | None = None,
    session_contacts: list[dict[str, Any]] | None = None,
    session_memories: list[dict[str, Any]] | None = None,
    repo: FirestoreRepository = repository,
) -> list[dict[str, Any]]:
    """
    Resolve a contact by name or relationship ('Mom', 'Rahul', 'Boss') across:
    1) Cloud Firestore contacts
    2) Active WebSocket session contacts snapshot
    3) Long-term memories mentioning phone/email for the relationship
    4) Optional Gmail messages if workspace_token is present
    """
    terms = _expand_query_terms(query)
    if not terms:
        return []

    candidates: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _add_if_matches(contact: dict[str, Any]) -> None:
        import re

        hay = (
            f"{contact.get('name', '')} {contact.get('relationship', '')} "
            f"{contact.get('phone', '')} {contact.get('email', '')}"
        ).lower()
        q_lower = query.strip().lower()
        matched = bool(q_lower and q_lower in hay)
        if not matched:
            matched = any(
                bool(re.search(rf"\b{re.escape(term)}\b", hay))
                for term in terms
            )
        if matched:
            key = (
                f"{str(contact.get('name', '')).lower()}|"
                f"{str(contact.get('phone', ''))}|"
                f"{str(contact.get('email', '')).lower()}"
            )
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(contact)

    for c in repo.list_contacts(uid, limit=200):
        _add_if_matches(c)

    for c in session_contacts or []:
        _add_if_matches(c)

    # Check memories for relationship hints (e.g., "Mom's phone number is +91...")
    if not candidates:
        memories = list(session_memories or [])
        try:
            memories.extend(m.to_dict() for m in repo.search_memories(uid, query, limit=5))
        except Exception:
            pass
        for mem in memories:
            hay = f"{mem.get('title', '')} {mem.get('content', '')}".lower()
            if any(term in hay for term in terms):
                import re

                phone_match = re.search(r"(\+?\d[\d\s().-]{7,}\d)", str(mem.get("content", "")))
                email_match = re.search(
                    r"([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})",
                    str(mem.get("content", "")),
                )
                if phone_match or email_match:
                    candidates.append(
                        {
                            "id": f"mem_ctc_{mem.get('id', 'hint')}",
                            "name": query.strip().title(),
                            "relationship": query.strip().lower(),
                            **({"phone": phone_match.group(1).strip()} if phone_match else {}),
                            **({"email": email_match.group(1).lower()} if email_match else {}),
                            "source": "memory",
                        }
                    )

    if not candidates and workspace_token:
        try:
            gmail_matches = await search_gmail_contacts(workspace_token, query)
            for item in gmail_matches:
                _add_if_matches(item)
        except Exception:
            pass

    return candidates[:8]
