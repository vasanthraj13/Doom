from __future__ import annotations

from typing import Any

from backend.agents.context import get_session_context
from backend.agents.device_agent import open_navigation
from backend.services import local_places_service


async def find_best_local_places(
    query: str,
    city: str = "",
    open_now: bool = False,
) -> dict[str, Any]:
    """
    Find the best local shops, restaurants, clinics, or services in a city
    with ratings, open status, and Google Maps links.
    """
    ctx = get_session_context()
    effective_city = (city or ctx.city or "").strip()
    return await local_places_service.search_local_places(
        query=query,
        city=effective_city,
        open_now=open_now,
        limit=5,
    )


async def navigate_to_place(
    place_name: str,
    city: str = "",
) -> dict[str, Any]:
    """Find a local place and immediately open Google Maps directions on the user's device."""
    ctx = get_session_context()
    effective_city = (city or ctx.city or "").strip()
    search_res = await local_places_service.search_local_places(
        query=place_name,
        city=effective_city,
        limit=1,
    )
    top_places = search_res.get("places") or []
    dest = (
        f"{top_places[0].get('name', place_name)} {top_places[0].get('address', effective_city)}".strip()
        if top_places
        else f"{place_name} {effective_city}".strip()
    )
    nav_res = await open_navigation(destination=dest)
    return {
        "place": top_places[0] if top_places else {"name": place_name},
        "navigation": nav_res,
    }
