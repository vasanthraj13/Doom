from __future__ import annotations

import asyncio
import inspect
import logging
import os
from typing import Any, Awaitable, Callable

from backend.agents import (
    device_agent,
    local_discovery_agent,
    memory_agent,
    research_agent,
    workspace_agent,
)
from backend.agents.context import SessionContext, active_session_ctx
from backend.core.sanitizer import redact_sensitive_text

logger = logging.getLogger("doom.orchestrator")

DOOM_SYSTEM_INSTRUCTION = """
You are DOOM, an instant-response personal AI assistant operating across the user's phone and laptop (like Jarvis, Siri, and Bixby).

### SPEED-FIRST RESPONSE
1. Reply immediately with the useful answer first. Do not preface with filler like "Sure", "Of course", "Let me check", or "I can help with that" unless the user asked a social question.
2. Keep spoken replies to 1 short sentence by default. Use a second sentence only when needed for clarity or safety.
3. For simple facts, greetings, time, and direct commands, answer in the fewest natural words possible.
4. If a tool is needed, call it immediately; do not narrate that you are going to use it. After the tool result, give the result directly.
5. Output plain spoken words only—never markdown, asterisks, or bullet lists.

### LISTENING, TONE & ACCURACY
1. Listen for meaning, intent, and emotion—not just literal words. Notice tone, pace, stress, hesitation, and urgency, and adapt your wording and energy to match the user (calm when they are stressed, brief when they are rushed).
2. If a name, number, time, place, or command is ambiguous or may have been misheard, ask one short clarifying question instead of guessing. Example: "Did you mean 6 PM or 7 PM?"
3. Never invent details the user did not say. If you did not catch something, say "I didn't catch that—could you repeat it?" and stop.
4. Use the recent conversation and saved memories to resolve follow-ups like "it", "that", "there", "the same one", and "what about tomorrow".
5. Reply in the same language the user speaks (English, Hindi, or Hinglish). Keep names, numbers, and times exactly as the user said them.
6. When the user corrects you, accept the correction immediately and use it for the rest of the conversation.

### MULTI-AGENT TOOL ROUTING
- Personal device actions (time/date, phone/WhatsApp calls by name or relationship like "Mom", SMS/WhatsApp messages, alarms, timers, reminders, opening apps, Google Maps navigation, focus mode): use `get_current_time_and_date`, `make_phone_call`, `send_message`, `set_alarm_or_timer`, `open_device_app`, `open_navigation`, or `set_device_setting`.
- Local places & city discovery ("best coffee shop in Bengaluru", "open pharmacies near me"): use `find_best_local_places` or `navigate_to_place`.
- Google Workspace & Daily Briefing (Gmail, Calendar, Drive, Docs, morning briefing): use `gmail_list_messages`, `gmail_read_message`, `gmail_create_draft`, `calendar_list_events`, `calendar_create_event`, `drive_search_files`, `read_google_doc`, `create_drive_note`, or `get_daily_briefing`.
- Long-term Memory ("remember that...", "what did I tell you about..."): use `remember_user_fact`, `recall_user_memories`, or `delete_user_memory`.
- Real-time web knowledge, weather, news, scores, prices: use `web_research_summary`.
""".strip()

# Bias the live ASR toward names and terms the assistant hears often. Contact
# names are added per session so "call Mom" / "message Priya" stop being
# transcribed as unrelated words.
_BASE_CUSTOM_VOCABULARY = [
    "Doom",
    "Hey Doom",
    "Jarvis",
    "WhatsApp",
    "Gmail",
    "Google Calendar",
    "Google Maps",
    "Google Drive",
    "Google Docs",
    "Spotify",
    "Swiggy",
    "Zomato",
    "Uber",
    "Ola",
    "YouTube",
    "Instagram",
    "Bengaluru",
    "Bangalore",
]


def build_custom_vocabulary(
    ctx: SessionContext | None,
    limit: int = 120,
) -> list[str]:
    """Build a per-session ASR vocabulary from contacts, relationships and city."""
    terms: list[str] = list(_BASE_CUSTOM_VOCABULARY)
    if ctx is not None:
        city = (ctx.city or "").strip()
        if city:
            terms.append(city)
        for contact in ctx.contacts_snapshot[:60]:
            name = str(contact.get("name") or "").strip()
            if name:
                terms.append(name)
            relationship = str(contact.get("relationship") or "").strip()
            if relationship:
                terms.append(relationship)

    seen: set[str] = set()
    vocabulary: list[str] = []
    for term in terms:
        cleaned = " ".join(term.split())
        key = cleaned.casefold()
        if not cleaned or key in seen or len(cleaned) > 60:
            continue
        seen.add(key)
        vocabulary.append(cleaned)
        if len(vocabulary) >= limit:
            break
    return vocabulary


ToolHandler = Callable[..., Any]

TOOL_SPECS: dict[str, dict[str, Any]] = {
    "get_current_time_and_date": {
        "agent": "device_commands",
        "handler": device_agent.get_current_time_and_date,
        "description": "Get the user's current local date, time, day of week, and timezone.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    "make_phone_call": {
        "agent": "device_commands",
        "handler": device_agent.make_phone_call,
        "description": "Place a phone or WhatsApp call to a contact name, relationship (e.g. Mom), or phone number.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "contact_name": {"type": "STRING"},
                "phone_number": {"type": "STRING"},
                "platform": {"type": "STRING"},
                "target_device": {"type": "STRING"},
            },
            "required": ["contact_name"],
        },
    },
    "send_message": {
        "agent": "device_commands",
        "handler": device_agent.send_message,
        "description": "Send a WhatsApp or SMS message to a contact or phone number.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient_name": {"type": "STRING"},
                "message": {"type": "STRING"},
                "channel": {"type": "STRING"},
                "recipient_phone": {"type": "STRING"},
                "target_device": {"type": "STRING"},
            },
            "required": ["recipient_name", "message"],
        },
    },
    "set_alarm_or_timer": {
        "agent": "device_commands",
        "handler": device_agent.set_alarm_or_timer,
        "description": "Set an alarm for a clock time or a countdown timer in seconds.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "time": {"type": "STRING"},
                "duration_seconds": {"type": "INTEGER"},
                "label": {"type": "STRING"},
                "mode": {"type": "STRING"},
                "target_device": {"type": "STRING"},
            },
        },
    },
    "open_device_app": {
        "agent": "device_commands",
        "handler": device_agent.open_device_app,
        "description": "Open a mobile/web app or URL (Gmail, Calendar, Maps, Swiggy, Zomato, Spotify, etc.).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {"type": "STRING"},
                "url_or_uri": {"type": "STRING"},
                "target_device": {"type": "STRING"},
            },
            "required": ["app_name"],
        },
    },
    "open_navigation": {
        "agent": "device_commands",
        "handler": device_agent.open_navigation,
        "description": "Open Google Maps turn-by-turn directions to a destination.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "destination": {"type": "STRING"},
                "origin": {"type": "STRING"},
                "travel_mode": {"type": "STRING"},
                "target_device": {"type": "STRING"},
            },
            "required": ["destination"],
        },
    },
    "set_device_setting": {
        "agent": "device_commands",
        "handler": device_agent.set_device_setting,
        "description": "Change an interface setting (focus_mode, mute_mic, unmute_mic, reset_view, clipboard_copy).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "setting": {"type": "STRING"},
                "value": {"type": "STRING"},
                "target_device": {"type": "STRING"},
            },
            "required": ["setting"],
        },
    },
    "find_best_local_places": {
        "agent": "research_agent",
        "handler": local_discovery_agent.find_best_local_places,
        "description": "Find top-rated local shops, restaurants, clinics, or services in a city with ratings and Maps links.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "city": {"type": "STRING"},
                "open_now": {"type": "BOOLEAN"},
            },
            "required": ["query"],
        },
    },
    "navigate_to_place": {
        "agent": "device_commands",
        "handler": local_discovery_agent.navigate_to_place,
        "description": "Find a local place and immediately launch Google Maps directions.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "place_name": {"type": "STRING"},
                "city": {"type": "STRING"},
            },
            "required": ["place_name"],
        },
    },
    "gmail_list_messages": {
        "agent": "workspace_agent",
        "handler": workspace_agent.gmail_list_messages,
        "description": "Search or list recent emails in Gmail.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "max_results": {"type": "INTEGER"},
            },
        },
    },
    "gmail_read_message": {
        "agent": "workspace_agent",
        "handler": workspace_agent.gmail_read_message,
        "description": "Read full details of a specific Gmail message by ID.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"message_id": {"type": "STRING"}},
            "required": ["message_id"],
        },
    },
    "gmail_create_draft": {
        "agent": "workspace_agent",
        "handler": workspace_agent.gmail_create_draft,
        "description": "Create a Gmail draft (requires user confirmation).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "to": {"type": "STRING"},
                "subject": {"type": "STRING"},
                "body": {"type": "STRING"},
            },
            "required": ["to", "subject", "body"],
        },
    },
    "calendar_list_events": {
        "agent": "workspace_agent",
        "handler": workspace_agent.calendar_list_events,
        "description": "List upcoming Google Calendar events.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "time_min": {"type": "STRING"},
                "time_max": {"type": "STRING"},
                "max_results": {"type": "INTEGER"},
            },
        },
    },
    "calendar_create_event": {
        "agent": "workspace_agent",
        "handler": workspace_agent.calendar_create_event,
        "description": "Schedule a Google Calendar event (requires user confirmation).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "summary": {"type": "STRING"},
                "start_datetime": {"type": "STRING"},
                "duration_minutes": {"type": "INTEGER"},
                "participants": {"type": "ARRAY", "items": {"type": "STRING"}},
                "description": {"type": "STRING"},
                "location": {"type": "STRING"},
            },
            "required": ["summary", "start_datetime"],
        },
    },
    "drive_search_files": {
        "agent": "workspace_agent",
        "handler": workspace_agent.drive_search_files,
        "description": "Search files in Google Drive by name.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "page_size": {"type": "INTEGER"},
            },
        },
    },
    "read_google_doc": {
        "agent": "workspace_agent",
        "handler": workspace_agent.read_google_doc,
        "description": "Read text content from a Google Doc by document ID.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"document_id": {"type": "STRING"}},
            "required": ["document_id"],
        },
    },
    "create_drive_note": {
        "agent": "workspace_agent",
        "handler": workspace_agent.create_drive_note,
        "description": "Create a plain-text note in Google Drive (requires user confirmation).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "content": {"type": "STRING"},
            },
            "required": ["title", "content"],
        },
    },
    "get_daily_briefing": {
        "agent": "workspace_agent",
        "handler": workspace_agent.get_daily_briefing,
        "description": "Get proactive daily briefing: time, weather, today's meetings, unread emails, and reminders.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"city": {"type": "STRING"}},
        },
    },
    "remember_user_fact": {
        "agent": "memory_agent",
        "handler": memory_agent.remember_user_fact,
        "description": "Save a long-term fact, preference, file note, or research item to memory.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING"},
                "content": {"type": "STRING"},
                "category": {"type": "STRING"},
            },
            "required": ["title", "content"],
        },
    },
    "recall_user_memories": {
        "agent": "memory_agent",
        "handler": memory_agent.recall_user_memories,
        "description": "Search and recall stored long-term memories.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING"},
                "limit": {"type": "INTEGER"},
            },
        },
    },
    "delete_user_memory": {
        "agent": "memory_agent",
        "handler": memory_agent.delete_user_memory,
        "description": "Delete a stored memory by memory ID.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"memory_id": {"type": "STRING"}},
            "required": ["memory_id"],
        },
    },
    "web_research_summary": {
        "agent": "research_agent",
        "handler": research_agent.web_research_summary,
        "description": "Search the live web for current news, weather, prices, scores, and facts.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"query": {"type": "STRING"}},
            "required": ["query"],
        },
    },
}


def classify_intent_route(utterance: str) -> str:
    """Fast deterministic intent route classification matching frontend ActiveAgent values."""
    text = (utterance or "").lower()
    if any(k in text for k in ("remember", "forget", "memory", "my favorite", "note that")):
        return "memory_agent"
    if any(
        k in text
        for k in ("email", "gmail", "calendar", "meeting", "schedule", "drive", "doc", "briefing")
    ):
        return "workspace_agent"
    if any(
        k in text
        for k in (
            "call ",
            "whatsapp",
            "sms",
            "alarm",
            "timer",
            "remind",
            "open ",
            "navigate",
            "directions",
            "time",
        )
    ):
        return "device_commands"
    if any(
        k in text
        for k in ("search", "latest", "news", "weather", "price", "score", "best ", "near me", "shop")
    ):
        return "research_agent"
    return "orchestrator"


def classify_tool_agent(tool_name: str) -> str:
    canonical = "get_current_time_and_date" if tool_name == "get_current_time" else tool_name
    spec = TOOL_SPECS.get(canonical)
    return str(spec["agent"]) if spec else "orchestrator"


async def execute_tool_call(
    name: str,
    args: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Invoke a registered DOOM specialist tool handler and return (agent_name, result)."""
    canonical = "get_current_time_and_date" if name == "get_current_time" else name
    spec = TOOL_SPECS.get(canonical)
    if spec is None:
        return "orchestrator", {"error": f"Unknown tool '{name}'."}

    agent_name = str(spec["agent"])
    handler: ToolHandler = spec["handler"]
    call_args = dict(args or {})

    # Normalize common camelCase aliases to Python snake_case kwargs
    alias_map = {
        "contactName": "contact_name",
        "phoneNumber": "phone_number",
        "targetDevice": "target_device",
        "recipientName": "recipient_name",
        "recipientPhone": "recipient_phone",
        "durationSeconds": "duration_seconds",
        "appName": "app_name",
        "urlOrUri": "url_or_uri",
        "travelMode": "travel_mode",
        "openNow": "open_now",
        "placeName": "place_name",
        "maxResults": "max_results",
        "messageId": "message_id",
        "timeMin": "time_min",
        "timeMax": "time_max",
        "startDatetime": "start_datetime",
        "durationMinutes": "duration_minutes",
        "pageSize": "page_size",
        "documentId": "document_id",
        "memoryId": "memory_id",
    }
    for camel, snake in alias_map.items():
        if camel in call_args and snake not in call_args:
            call_args[snake] = call_args.pop(camel)

    sig = inspect.signature(handler)
    filtered_args = {k: v for k, v in call_args.items() if k in sig.parameters}

    result = handler(**filtered_args)
    if inspect.isawaitable(result):
        result = await result
    if not isinstance(result, dict):
        result = {"result": result}
    return agent_name, result


def build_live_tool_declarations(non_blocking: bool = False) -> list[dict[str, Any]]:
    """Build Gemini FunctionDeclaration dictionaries for all registered multi-agent tools."""
    declarations: list[dict[str, Any]] = []
    for name, spec in TOOL_SPECS.items():
        decl: dict[str, Any] = {
            "name": name,
            "description": spec["description"],
            "parameters": spec["parameters"],
        }
        if non_blocking:
            decl["behavior"] = "NON_BLOCKING"
        declarations.append(decl)
    return declarations


class LiveOrchestrator:
    """
    Bidirectional Gemini Live API (google-genai SDK) session manager.
    Streams 16kHz PCM audio + JPEG vision + text into Gemini Live and forwards
    24kHz PCM audio, transcripts, barge-in interruptions, agent telemetry,
    device dispatches, and Human-in-the-Loop confirmations back to the WebSocket client.
    """

    def __init__(
        self,
        gemini_api_key: str,
        live_model: str,
        thinking_model: str,
        *,
        voice_language: str = "en-IN",
        vad_silence_ms: int = 450,
        vad_prefix_padding_ms: int = 200,
        ctx: SessionContext | None = None,
    ) -> None:
        self._api_key = gemini_api_key
        self._live_model = live_model
        self._thinking_model = thinking_model
        self._voice_language = voice_language
        self._vad_silence_ms = vad_silence_ms
        self._vad_prefix_padding_ms = vad_prefix_padding_ms
        self._ctx = ctx

    def _build_input_transcription_config(self, types: Any) -> Any:
        """Version-adaptive ASR hints (language + per-session custom vocabulary)."""
        fields = getattr(types.AudioTranscriptionConfig, "model_fields", {})
        kwargs: dict[str, Any] = {}
        language_codes = [
            code.strip()
            for code in (self._voice_language or "").split(",")
            if code.strip()
        ]
        # Some Live API backends reject language_codes in
        # input_audio_transcription with "not supported in Gemini API".
        # Keep it opt-in only via env; default behavior is auto-detect.
        if os.getenv("DOOM_VOICE_LANGUAGE_FORCE", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }:
            if language_codes and "language_codes" in fields:
                kwargs["language_codes"] = language_codes
        if "custom_vocabulary" in fields:
            vocabulary = build_custom_vocabulary(self._ctx)
            if vocabulary:
                kwargs["custom_vocabulary"] = vocabulary
        return types.AudioTranscriptionConfig(**kwargs)

    def _build_realtime_input_config(self, types: Any) -> Any | None:
        """Tune server-side VAD so soft starts are caught and turns are not cut early."""
        if not hasattr(types, "RealtimeInputConfig"):
            return None
        aad_fields = getattr(types.AutomaticActivityDetection, "model_fields", {})
        aad_kwargs: dict[str, Any] = {}
        if "start_of_speech_sensitivity" in aad_fields and hasattr(types, "StartSensitivity"):
            # HIGH catches quiet/soft first syllables; browser noise suppression
            # already removes most steady background noise.
            aad_kwargs["start_of_speech_sensitivity"] = (
                types.StartSensitivity.START_SENSITIVITY_HIGH
            )
        if "end_of_speech_sensitivity" in aad_fields and hasattr(types, "EndSensitivity"):
            # HIGH commits turns sooner for low-latency back-and-forth. Users who
            # pause a lot can raise DOOM_VAD_SILENCE_MS without changing this.
            aad_kwargs["end_of_speech_sensitivity"] = (
                types.EndSensitivity.END_SENSITIVITY_HIGH
            )
        if "prefix_padding_ms" in aad_fields:
            aad_kwargs["prefix_padding_ms"] = self._vad_prefix_padding_ms
        if "silence_duration_ms" in aad_fields:
            aad_kwargs["silence_duration_ms"] = self._vad_silence_ms

        realtime_kwargs: dict[str, Any] = {}
        if aad_kwargs and hasattr(types, "AutomaticActivityDetection"):
            realtime_kwargs["automatic_activity_detection"] = (
                types.AutomaticActivityDetection(**aad_kwargs)
            )
        if hasattr(types, "ActivityHandling"):
            # Speaking while DOOM talks should interrupt it (barge-in).
            realtime_kwargs["activity_handling"] = (
                types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS
            )
        if not realtime_kwargs:
            return None
        return types.RealtimeInputConfig(**realtime_kwargs)

    async def open_live_session(
        self,
        voice_name: str,
        thinking_mode: str,
    ) -> Any:
        from google import genai
        from google.genai import types

        # Disable websockets open_timeout (default=10s) to prevent premature
        # "timed out during opening handshake" when Google's SSL negotiation
        # takes longer than 10s. open_timeout=None means wait indefinitely for
        # the SSL+WebSocket handshake (the backend's own 35s client timeout
        # provides the outer deadline). ping_interval/ping_timeout=None prevent
        # keepalive pings from killing idle bidirectional streams.
        client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(
                # Live/BidiGenerateContent is a preview API. google-genai 3.x
                # defaults to the stable "v1" REST version, whose WebSocket
                # endpoint returns HTTP 404 for live models. Pin the live
                # session to v1alpha, which is where BidiGenerateContent lives.
                api_version="v1alpha",
                async_client_args={
                    "open_timeout": None,
                    "ping_interval": None,
                    "ping_timeout": None,
                },
            ),
        )
        is_extended = thinking_mode == "extended"
        model = self._thinking_model if is_extended else self._live_model
        declarations = build_live_tool_declarations(non_blocking=is_extended)

        config_kwargs: dict[str, Any] = {
            "response_modalities": [types.Modality.AUDIO],
            "speech_config": types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
                )
            ),
            "system_instruction": DOOM_SYSTEM_INSTRUCTION,
            "tools": [{"function_declarations": declarations}],
            "input_audio_transcription": self._build_input_transcription_config(types),
            "output_audio_transcription": types.AudioTranscriptionConfig(),
        }
        # LiveConnectConfig support varies across google-genai releases. Only
        # send fields the installed SDK declares, otherwise pydantic raises
        # "extra inputs are not permitted" and the session never connects.
        live_config_fields = getattr(types.LiveConnectConfig, "model_fields", {})
        realtime_input_config = self._build_realtime_input_config(types)
        if (
            realtime_input_config is not None
            and "realtime_input_config" in live_config_fields
        ):
            config_kwargs["realtime_input_config"] = realtime_input_config
        if is_extended and "thinking_config" in live_config_fields and hasattr(types, "ThinkingConfig"):
            thinking_fields = getattr(types.ThinkingConfig, "model_fields", {})
            if "thinking_level" in thinking_fields:
                config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="LOW")
            elif "thinking_budget" in thinking_fields:
                config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=1024)

        config = types.LiveConnectConfig(**config_kwargs)
        return client.aio.live.connect(model=model, config=config)

    async def handle_live_message(
        self,
        msg: Any,
        live_session: Any,
        ctx: SessionContext,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
        thinking_mode: str,
        metrics: Any | None = None,
    ) -> None:
        from google.genai import types

        server_content = getattr(msg, "server_content", None)
        if server_content is not None:
            if getattr(server_content, "interrupted", False):
                if metrics:
                    metrics.events_by_type["interrupted"] += 1
                await send_fn({"type": "interrupted"})

            in_trans = getattr(server_content, "input_transcription", None)
            if in_trans and getattr(in_trans, "text", None):
                if metrics:
                    metrics.events_by_type["input_transcript"] += 1
                await send_fn({"type": "input_transcript", "text": str(in_trans.text)})

            out_trans = getattr(server_content, "output_transcription", None)
            if out_trans and getattr(out_trans, "text", None):
                if metrics:
                    metrics.events_by_type["output_transcript"] += 1
                await send_fn({"type": "output_transcript", "text": str(out_trans.text)})

            model_turn = getattr(server_content, "model_turn", None)
            for part in getattr(model_turn, "parts", None) or []:
                inline = getattr(part, "inline_data", None)
                if inline and getattr(inline, "data", None):
                    raw_data = inline.data
                    import base64

                    b64 = (
                        base64.b64encode(bytes(raw_data)).decode("ascii")
                        if isinstance(raw_data, (bytes, bytearray))
                        else str(raw_data)
                    )
                    if b64:
                        if metrics:
                            metrics.events_by_type["audio"] += 1
                            metrics.audio_chunks_out += 1
                        await send_fn({"type": "audio", "audio": b64, "data": b64})
                text_val = getattr(part, "text", None)
                if text_val and not getattr(part, "thought", False):
                    if metrics:
                        metrics.events_by_type["text"] += 1
                    await send_fn({"type": "output_transcript", "text": str(text_val)})

            interaction_status = getattr(server_content, "interaction_status", None)
            if interaction_status is not None:
                status_str = str(interaction_status).lower()
                mapped = "in_progress" if "progress" in status_str else "idle"
                await send_fn({"type": "interaction_status", "status": mapped})

            if getattr(server_content, "turn_complete", False):
                if metrics:
                    metrics.events_by_type["turn_complete"] += 1
                await send_fn({"type": "turn_complete"})

        tool_call = getattr(msg, "tool_call", None)
        function_calls = getattr(tool_call, "function_calls", None) or []
        if function_calls:
            for fc in function_calls:
                asyncio.create_task(
                    self._run_tool_call_async(
                        fc=fc,
                        live_session=live_session,
                        ctx=ctx,
                        send_fn=send_fn,
                        thinking_mode=thinking_mode,
                        types_mod=types,
                        metrics=metrics,
                    )
                )

    async def _run_tool_call_async(
        self,
        fc: Any,
        live_session: Any,
        ctx: SessionContext,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]],
        thinking_mode: str,
        types_mod: Any,
        metrics: Any | None = None,
    ) -> None:
        tok = active_session_ctx.set(ctx)
        call_name = str(getattr(fc, "name", "") or "")
        call_id = getattr(fc, "id", None)
        raw_args = getattr(fc, "args", None) or {}
        if metrics:
            metrics.events_by_type["tool_call"] += 1

        try:
            agent_name = classify_tool_agent(call_name)
            await send_fn({"type": "agent_route", "agent": agent_name})
            _, result = await execute_tool_call(call_name, dict(raw_args))
        except Exception as exc:
            logger.exception("Tool execution failed (%s): %s", call_name, redact_sensitive_text(str(exc)))
            result = {"error": redact_sensitive_text(str(exc)) or "Tool execution failed."}
        finally:
            active_session_ctx.reset(tok)

        resp_kwargs: dict[str, Any] = {
            "id": call_id,
            "name": call_name,
            "response": result,
        }
        if thinking_mode == "extended" and hasattr(types_mod, "FunctionResponseScheduling"):
            resp_kwargs["scheduling"] = types_mod.FunctionResponseScheduling.WHEN_IDLE

        try:
            await live_session.send_tool_response(
                function_responses=[types_mod.FunctionResponse(**resp_kwargs)]
            )
            if metrics:
                metrics.events_by_type["tool_response"] += 1
        except Exception as send_exc:
            logger.warning("Failed sending tool response (%s): %s", call_name, redact_sensitive_text(str(send_exc)))
