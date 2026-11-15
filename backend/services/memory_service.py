from __future__ import annotations

from typing import Any

from backend.db.firestore import FirestoreRepository, MemoryRecord, repository


def remember_fact(
    uid: str,
    title: str,
    content: str,
    category: str = "fact",
    source: str = "memory_agent",
    repo: FirestoreRepository = repository,
) -> MemoryRecord:
    return repo.save_memory(
        uid=uid,
        title=title,
        content=content,
        category=category,
        source=source,
    )


def list_memories(
    uid: str,
    limit: int = 50,
    repo: FirestoreRepository = repository,
) -> list[dict[str, Any]]:
    return [m.to_dict() for m in repo.list_memories(uid, limit=limit)]


def recall_memories(
    uid: str,
    query: str = "",
    limit: int = 8,
    session_memories: list[dict[str, Any]] | None = None,
    repo: FirestoreRepository = repository,
) -> list[dict[str, Any]]:
    stored = [m.to_dict() for m in repo.search_memories(uid, query, limit=limit)]
    if not session_memories:
        return stored[:limit]

    q = (query or "").strip().lower()
    tokens = [t for t in q.split() if t]
    seen_ids = {m["id"] for m in stored}
    combined = list(stored)
    for item in session_memories:
        item_id = str(item.get("id", ""))
        if item_id in seen_ids:
            continue
        hay = f"{item.get('title', '')} {item.get('content', '')} {item.get('category', '')}".lower()
        if not tokens or any(tok in hay for tok in tokens):
            combined.append(item)
            seen_ids.add(item_id)
    return combined[:limit]


def delete_memory(
    uid: str,
    memory_id: str,
    repo: FirestoreRepository = repository,
) -> bool:
    return repo.delete_memory(uid, memory_id)
