from __future__ import annotations

from typing import Any

from backend.agents.context import get_session_context
from backend.services import memory_service


async def remember_user_fact(
    title: str,
    content: str,
    category: str = "fact",
) -> dict[str, Any]:
    """Store a durable user fact, preference, file note, or research takeaway in Cloud Firestore."""
    ctx = get_session_context()
    uid = ctx.uid
    if not uid:
        return {"error": "Missing user session."}

    record = memory_service.remember_fact(
        uid=uid,
        title=title,
        content=content,
        category=category,
        source="memory_agent",
    )
    mem_dict = record.to_dict()
    ctx.memories_snapshot.insert(0, mem_dict)
    await ctx.emit({"type": "memory_save", "memory": mem_dict})
    return {"saved": True, "memory": mem_dict}


async def recall_user_memories(query: str = "", limit: int = 8) -> dict[str, Any]:
    """Recall relevant long-term user memories from Cloud Firestore."""
    ctx = get_session_context()
    uid = ctx.uid
    if not uid:
        return {"memories": [], "count": 0}

    matches = memory_service.recall_memories(
        uid=uid,
        query=query,
        limit=limit,
        session_memories=ctx.memories_snapshot,
    )
    return {"memories": matches, "count": len(matches)}


async def delete_user_memory(memory_id: str) -> dict[str, Any]:
    """Delete a stored long-term memory by ID."""
    ctx = get_session_context()
    uid = ctx.uid
    if not uid:
        return {"error": "Missing user session."}

    deleted = memory_service.delete_memory(uid=uid, memory_id=memory_id)
    ctx.memories_snapshot = [
        m for m in ctx.memories_snapshot if str(m.get("id")) != memory_id
    ]
    await ctx.emit({"type": "memory_delete", "memoryId": memory_id})
    return {"deleted": deleted, "memoryId": memory_id}
