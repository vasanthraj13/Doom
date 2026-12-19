from __future__ import annotations

import asyncio
from typing import Any

from backend.core.sanitizer import sanitize_plain_text


async def web_research_summary(query: str) -> dict[str, Any]:
    """Perform real-time web research via Gemini Google Search Grounding."""
    from google import genai
    from google.genai import types

    from backend.config import get_settings

    cfg = get_settings()
    if not cfg.gemini_api_key:
        return {"summary": "Web research requires GEMINI_API_KEY.", "grounded": False, "sources": []}

    prompt = (
        "Answer concisely in 1 to 2 short spoken sentences with zero markdown or bullets: "
        f"{sanitize_plain_text(query, 400)}"
    )

    def _run() -> dict[str, Any]:
        client = genai.Client(api_key=cfg.gemini_api_key)
        try:
            resp = client.models.generate_content(
                model=cfg.doom_agent_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())]
                ),
            )
            sources: list[str] = []
            candidates = getattr(resp, "candidates", None) or []
            if candidates:
                gm = getattr(candidates[0], "grounding_metadata", None)
                for chunk in (getattr(gm, "grounding_chunks", None) or [])[:5]:
                    web_obj = getattr(chunk, "web", None)
                    if web_obj and getattr(web_obj, "uri", None):
                        sources.append(str(web_obj.uri))
            return {
                "summary": sanitize_plain_text(getattr(resp, "text", "") or "No results found.", 1200),
                "grounded": True,
                "sources": sources,
            }
        except Exception as exc:
            msg = str(exc)
            if any(k in msg for k in ("429", "RESOURCE_EXHAUSTED", "quota", "403")):
                fallback = client.models.generate_content(
                    model=cfg.doom_agent_model,
                    contents=prompt,
                )
                return {
                    "summary": sanitize_plain_text(getattr(fallback, "text", "") or "Unable to answer right now.", 1200),
                    "grounded": False,
                    "sources": [],
                }
            raise

    return await asyncio.to_thread(_run)
