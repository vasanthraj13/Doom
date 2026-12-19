from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote_plus

from backend.core.sanitizer import redact_sensitive_text, sanitize_plain_text

logger = logging.getLogger("doom.places")


def _maps_search_url(query: str, city: str = "") -> str:
    combined = f"{query.strip()} {city.strip()}".strip()
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(combined)}"


def _maps_directions_url(destination: str, origin: str = "", travel_mode: str = "driving") -> str:
    url = f"https://www.google.com/maps/dir/?api=1&destination={quote_plus(destination.strip())}"
    if origin.strip():
        url += f"&origin={quote_plus(origin.strip())}"
    if travel_mode in {"driving", "walking", "bicycling", "transit"}:
        url += f"&travelmode={travel_mode}"
    return url


async def search_local_places(
    query: str,
    city: str = "",
    open_now: bool = False,
    limit: int = 5,
    latitude: float | None = None,
    longitude: float | None = None,
    maps_api_key: str | None = None,
    gemini_api_key: str | None = None,
    agent_model: str = "gemini-3.8-flash",
) -> dict[str, Any]:
    """
    Search for top local businesses, restaurants, clinics, or services in a city.
    Uses Google Places API (New) when GOOGLE_MAPS_API_KEY is available, or
    Gemini Google Maps / Google Search Grounding otherwise.
    """
    clean_query = sanitize_plain_text(query, 200)
    clean_city = sanitize_plain_text(city, 120)
    if not clean_query:
        return {"places": [], "summary": "Please specify what kind of place you are looking for."}

    if maps_api_key is None or gemini_api_key is None:
        try:
            from backend.config import get_settings

            cfg = get_settings()
            maps_api_key = cfg.google_maps_api_key if maps_api_key is None else maps_api_key
            gemini_api_key = cfg.gemini_api_key if gemini_api_key is None else gemini_api_key
            agent_model = cfg.doom_agent_model or agent_model
        except Exception:
            maps_api_key = maps_api_key or ""
            gemini_api_key = gemini_api_key or ""

    text_query = f"{clean_query} in {clean_city}" if clean_city else clean_query
    bounded = max(1, min(limit, 8))

    # 1. Google Places API (New) for structured ratings, opening hours, and Maps URIs
    if maps_api_key:
        try:
            import httpx

            payload: dict[str, Any] = {
                "textQuery": text_query,
                "maxResultCount": bounded,
                "rankPreference": "RELEVANCE",
            }
            if open_now:
                payload["openNow"] = True
            if latitude is not None and longitude is not None:
                payload["locationBias"] = {
                    "circle": {
                        "center": {"latitude": latitude, "longitude": longitude},
                        "radius": 10000.0,
                    }
                }
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(
                    "https://places.googleapis.com/v1/places:searchText",
                    json=payload,
                    headers={
                        "X-Goog-Api-Key": maps_api_key,
                        "X-Goog-FieldMask": (
                            "places.displayName,places.formattedAddress,places.rating,"
                            "places.userRatingCount,places.currentOpeningHours.openNow,"
                            "places.googleMapsUri"
                        ),
                    },
                )
            if resp.status_code == 200:
                places_raw = resp.json().get("places") or []
                places: list[dict[str, Any]] = []
                for p in places_raw[:bounded]:
                    name = sanitize_plain_text(p.get("displayName", {}).get("text", ""), 160)
                    address = sanitize_plain_text(p.get("formattedAddress", ""), 240)
                    places.append(
                        {
                            "name": name,
                            "address": address,
                            "rating": p.get("rating"),
                            "reviewCount": p.get("userRatingCount"),
                            "openNow": p.get("currentOpeningHours", {}).get("openNow"),
                            "mapsUri": p.get("googleMapsUri") or _maps_search_url(name or clean_query, clean_city),
                        }
                    )
                if places:
                    top = places[0]
                    return {
                        "source": "google_places",
                        "query": text_query,
                        "places": places,
                        "summary": (
                            f"Top pick is {top['name']}"
                            + (f" rated {top['rating']}" if top.get("rating") else "")
                            + (f" at {top['address']}." if top.get("address") else ".")
                        ),
                    }
        except Exception as exc:
            logger.warning("Places API lookup failed, falling back to Gemini grounding: %s", redact_sensitive_text(str(exc)))

    # 2. Gemini Google Maps / Google Search Grounding
    if gemini_api_key:
        prompt = (
            f"Find the top {bounded} best options for '{text_query}'"
            + (" currently open right now" if open_now else "")
            + ". Include ratings, neighborhood/address, and opening hours in plain concise spoken text."
        )

        def _query_gemini_maps() -> dict[str, Any]:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=gemini_api_key)
            # First try google_maps grounding tool (no response_mime_type / response_schema allowed)
            try:
                tool_config = None
                if latitude is not None and longitude is not None:
                    tool_config = types.ToolConfig(
                        retrieval_config=types.RetrievalConfig(
                            lat_lng=types.LatLng(latitude=latitude, longitude=longitude)
                        )
                    )
                resp = client.models.generate_content(
                    model=agent_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        tools=[types.Tool(google_maps=types.GoogleMaps())],
                        tool_config=tool_config,
                    ),
                )
            except Exception:
                resp = client.models.generate_content(
                    model=agent_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        tools=[types.Tool(google_search=types.GoogleSearch())]
                    ),
                )

            places_out: list[dict[str, Any]] = []
            candidates = getattr(resp, "candidates", None) or []
            if candidates:
                gm = getattr(candidates[0], "grounding_metadata", None)
                chunks = getattr(gm, "grounding_chunks", None) or []
                for chunk in chunks[:bounded]:
                    maps_obj = getattr(chunk, "maps", None)
                    web_obj = getattr(chunk, "web", None)
                    if maps_obj and getattr(maps_obj, "uri", None):
                        places_out.append(
                            {
                                "name": sanitize_plain_text(getattr(maps_obj, "title", "") or clean_query, 160),
                                "mapsUri": str(maps_obj.uri),
                            }
                        )
                    elif web_obj and getattr(web_obj, "uri", None):
                        places_out.append(
                            {
                                "name": sanitize_plain_text(getattr(web_obj, "title", "") or clean_query, 160),
                                "mapsUri": str(web_obj.uri),
                            }
                        )

            summary = sanitize_plain_text(getattr(resp, "text", "") or "", 1200)
            if not places_out:
                places_out.append(
                    {
                        "name": text_query,
                        "mapsUri": _maps_search_url(clean_query, clean_city),
                    }
                )
            return {
                "source": "gemini_grounding",
                "query": text_query,
                "places": places_out,
                "summary": summary or f"Opened search results for {text_query}.",
            }

        try:
            return await asyncio.to_thread(_query_gemini_maps)
        except Exception as exc:
            logger.warning("Gemini Maps/Search grounding failed: %s", redact_sensitive_text(str(exc)))

    # 3. Deterministic Maps deep-link fallback
    fallback_uri = _maps_search_url(clean_query, clean_city)
    return {
        "source": "maps_link",
        "query": text_query,
        "places": [{"name": text_query, "mapsUri": fallback_uri}],
        "summary": f"Here is the Google Maps search link for {text_query}.",
    }
