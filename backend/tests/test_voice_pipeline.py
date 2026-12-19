from __future__ import annotations

import asyncio
import base64
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.agents import device_agent
from backend.agents.live_orchestrator import (
    LiveOrchestrator,
    build_custom_vocabulary,
    build_live_tool_declarations,
)
from backend.config import get_settings


class _FakeLiveSession:
    """Simulated google-genai AsyncSession modeling 16kHz input -> tool call -> 24kHz audio + transcript."""

    def __init__(self) -> None:
        self.realtime_audio_inputs: list[bytes] = []
        self.client_contents: list[tuple[object, bool]] = []
        self.tool_responses: list[object] = []
        self._incoming: asyncio.Queue[object | None] = asyncio.Queue()

    async def __aenter__(self) -> "_FakeLiveSession":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._incoming.put(None)

    async def send_realtime_input(self, **kwargs) -> None:
        audio_blob = kwargs.get("audio")
        if audio_blob is not None:
            data = getattr(audio_blob, "data", b"")
            self.realtime_audio_inputs.append(bytes(data))
            # Trigger simulated Gemini Live tool call after receiving 16kHz PCM audio
            if len(self.realtime_audio_inputs) == 1:
                await self._incoming.put(
                    SimpleNamespace(
                        server_content=SimpleNamespace(
                            input_transcription=SimpleNamespace(text="Hey Doom, what time is it?"),
                            output_transcription=None,
                            model_turn=None,
                            interrupted=False,
                            turn_complete=False,
                            interaction_status=None,
                        ),
                        tool_call=SimpleNamespace(
                            function_calls=[
                                SimpleNamespace(
                                    id="fc_time_001",
                                    name="get_current_time_and_date",
                                    args={},
                                )
                            ]
                        ),
                    )
                )

    async def send_client_content(self, turns=None, turn_complete: bool = True) -> None:
        self.client_contents.append((turns, turn_complete))
        prompt = ""
        parts = getattr(turns, "parts", None) or []
        if parts:
            prompt = str(getattr(parts[0], "text", "") or "")
        pcm_24k = b"\x10\x00\x20\x00" * 120
        await self._incoming.put(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=SimpleNamespace(text=f"Echo: {prompt}"),
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(
                                    data=pcm_24k,
                                    mime_type="audio/pcm;rate=24000",
                                ),
                                text=None,
                                thought=False,
                            )
                        ]
                    ),
                    turn_complete=True,
                    interaction_status=None,
                ),
                tool_call=None,
            )
        )

    async def send_tool_response(self, function_responses=None) -> None:
        responses = list(function_responses or [])
        self.tool_responses.extend(responses)
        resp = responses[0].response if responses else {}
        local_time = resp.get("localTime", "12:00:00 PM")
        tz_name = resp.get("timezone", "Asia/Kolkata")
        pcm_24k = b"\x10\x00\x20\x00" * 120  # 240 bytes of deterministic 24kHz PCM16
        await self._incoming.put(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=SimpleNamespace(
                        text=f"It is currently {local_time} in {tz_name}."
                    ),
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(
                                    data=pcm_24k,
                                    mime_type="audio/pcm;rate=24000",
                                ),
                                text=None,
                                thought=False,
                            )
                        ]
                    ),
                    turn_complete=True,
                    interaction_status=None,
                ),
                tool_call=None,
            )
        )

    async def receive(self):
        # Mirrors google-genai's AsyncSession.receive(): it yields exactly one
        # complete model turn, then returns. The server must call it again for
        # the next turn (regression test for the "speaks once then disconnects"
        # bug).
        while True:
            item = await self._incoming.get()
            if item is None:
                return
            yield item
            server_content = getattr(item, "server_content", None)
            if server_content is not None and getattr(server_content, "turn_complete", False):
                return


class VoicePipelineIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def test_custom_vocabulary_includes_contacts_and_city(self) -> None:
        from backend.agents.context import SessionContext

        ctx = SessionContext(
            uid="vocab_user",
            city="Chennai",
            contacts_snapshot=[{"name": "Priya", "relationship": "Mom"}],
        )
        vocabulary = build_custom_vocabulary(ctx)
        self.assertIn("Doom", vocabulary)
        self.assertIn("Priya", vocabulary)
        self.assertIn("Mom", vocabulary)
        self.assertIn("Chennai", vocabulary)

    async def test_live_orchestrator_config_and_tool_declarations_valid(self) -> None:
        from google import genai
        from google.genai import types

        captured: dict[str, object] = {}

        class _StubClient:
            def __init__(self, api_key: str, **kwargs: Any) -> None:
                captured["api_key"] = api_key
                captured["http_options"] = kwargs.get("http_options")
                self.aio = SimpleNamespace(
                    live=SimpleNamespace(connect=self._connect)
                )

            def _connect(self, model: str, config: types.LiveConnectConfig) -> str:
                captured["model"] = model
                captured["config"] = config
                captured.setdefault("calls", []).append(
                    {"model": model, "config": config}
                )
                return "live-cm"

        with patch.object(genai, "Client", _StubClient):
            orchestrator = LiveOrchestrator(
                gemini_api_key="AIzaSyTestDummyKeyForUnitCheck1234",
                live_model="gemini-3.8-live",
                thinking_model="gemini-3.8-live-extended-thinking",
            )
            cm = await orchestrator.open_live_session(
                voice_name="Zephyr",
                thinking_mode="standard",
            )
            self.assertEqual(cm, "live-cm")

            # Extended thinking must connect too (previously raised a pydantic
            # "extra inputs are not permitted" error for ThinkingConfig).
            cm_ext = await orchestrator.open_live_session(
                voice_name="Zephyr",
                thinking_mode="extended",
            )
            self.assertEqual(cm_ext, "live-cm")

        calls = captured.get("calls")
        assert isinstance(calls, list) and len(calls) == 2
        std_call, ext_call = calls

        self.assertEqual(std_call["model"], "gemini-3.8-live")
        cfg = std_call["config"]
        assert isinstance(cfg, types.LiveConnectConfig)
        self.assertIn(types.Modality.AUDIO, cfg.response_modalities or [])
        self.assertGreaterEqual(len(build_live_tool_declarations()), 20)

        # Listening accuracy: custom vocabulary + tuned server-side VAD.
        # language_codes is opt-in; some Live backends reject it.
        if os.getenv("DOOM_VOICE_LANGUAGE_FORCE", "").strip().lower() in {"1", "true", "yes"}:
            self.assertEqual(cfg.input_audio_transcription.language_codes, ["en-IN"])
        if "custom_vocabulary" in types.AudioTranscriptionConfig.model_fields:
            self.assertIn("Doom", cfg.input_audio_transcription.custom_vocabulary or [])
        self.assertIsNotNone(cfg.realtime_input_config)
        aad = cfg.realtime_input_config.automatic_activity_detection
        self.assertEqual(aad.silence_duration_ms, 450)
        self.assertEqual(aad.prefix_padding_ms, 200)
        self.assertEqual(
            aad.start_of_speech_sensitivity,
            types.StartSensitivity.START_SENSITIVITY_HIGH,
        )
        self.assertEqual(
            aad.end_of_speech_sensitivity,
            types.EndSensitivity.END_SENSITIVITY_HIGH,
        )
        self.assertEqual(
            cfg.realtime_input_config.activity_handling,
            types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
        )
        self.assertIn("tone", (cfg.system_instruction or "").lower())

        http_options = captured.get("http_options")
        self.assertIsInstance(http_options, types.HttpOptions)
        # Live/BidiGenerateContent lives under v1alpha; the 3.x SDK default
        # "v1" WebSocket endpoint returns HTTP 404.
        self.assertEqual(http_options.api_version, "v1alpha")

        self.assertEqual(ext_call["model"], "gemini-3.8-live-extended-thinking")
        ext_cfg = ext_call["config"]
        if "thinking_config" in types.LiveConnectConfig.model_fields:
            self.assertIsNotNone(ext_cfg.thinking_config)
            self.assertEqual(
                ext_cfg.thinking_config.thinking_level,
                types.ThinkingLevel.LOW,
            )

    def test_e2e_ws_live_audio_to_device_agent_time_tool_to_audio_reply(self) -> None:
        from fastapi.testclient import TestClient
        from backend.core.security import AuthenticatedUser
        from backend.main import create_app

        old_env = os.environ.get("ENV")
        old_mock = os.environ.get("DOOM_TEST_MOCK_LIVE")
        old_key = os.environ.get("GEMINI_API_KEY")

        os.environ["ENV"] = "test"
        os.environ["DOOM_TEST_MOCK_LIVE"] = "0"
        os.environ["GEMINI_API_KEY"] = "AIzaSyTestDummyKeyForUnitCheck1234"
        get_settings.cache_clear()

        fake_session = _FakeLiveSession()
        mock_user = AuthenticatedUser(
            uid="voice_pipeline_user",
            email="voice@example.com",
            email_verified=True,
            name="Voice Tester",
        )

        async def _fake_open_live_session(self, voice_name: str, thinking_mode: str):
            return fake_session

        try:
            app = create_app()
            with patch(
                "backend.api.ws_live.verify_firebase_token",
                return_value=mock_user,
            ), patch.object(
                LiveOrchestrator,
                "open_live_session",
                _fake_open_live_session,
            ):
                client = TestClient(app)
                with client.websocket_connect("/ws/live") as ws:
                    # Omit timezone/utcOffsetMinutes to verify default Asia/Kolkata (+330)
                    ws.send_json(
                        {
                            "type": "init",
                            "idToken": "mock.firebase.id.token",
                            "voiceName": "Zephyr",
                            "deviceType": "laptop",
                        }
                    )
                    ready = ws.receive_json()
                    self.assertEqual(ready["type"], "session_ready")
                    self.assertEqual(ready["model"], "gemini-3.8-live")

                    # Send 16kHz mono PCM16 base64 chunk
                    pcm_16k = b"\x01\x00\x02\x00" * 320
                    ws.send_json(
                        {
                            "type": "audio",
                            "audio": base64.b64encode(pcm_16k).decode("ascii"),
                        }
                    )

                    received: list[dict] = []
                    for _ in range(10):
                        msg = ws.receive_json()
                        received.append(msg)
                        if msg.get("type") == "turn_complete":
                            break

                    types_seen = [m.get("type") for m in received]
                    self.assertIn("input_transcript", types_seen)
                    self.assertIn("agent_route", types_seen)
                    self.assertIn("audio", types_seen)
                    self.assertIn("output_transcript", types_seen)
                    self.assertIn("turn_complete", types_seen)

                    route_msg = next(m for m in received if m.get("type") == "agent_route")
                    self.assertEqual(route_msg["agent"], "device_commands")

                    audio_msg = next(m for m in received if m.get("type") == "audio")
                    decoded_out = base64.b64decode(audio_msg["data"])
                    self.assertEqual(audio_msg["audio"], audio_msg["data"])
                    self.assertEqual(len(decoded_out), 480)

                    transcript_msg = next(
                        m for m in received if m.get("type") == "output_transcript"
                    )
                    self.assertIn("Asia/Kolkata", transcript_msg["text"])

                    # Confirm Gemini Live received 16kHz PCM bytes and tool response with IST
                    self.assertEqual(fake_session.realtime_audio_inputs, [pcm_16k])
                    self.assertEqual(len(fake_session.tool_responses), 1)
                    tool_payload = fake_session.tool_responses[0].response
                    self.assertEqual(tool_payload["timezone"], "Asia/Kolkata")
                    self.assertEqual(tool_payload["utcOffsetMinutes"], 330)
                    self.assertEqual(
                        device_agent.get_current_time_and_date()["timezone"],
                        "Asia/Kolkata",
                    )
        finally:
            if old_env is None:
                os.environ.pop("ENV", None)
            else:
                os.environ["ENV"] = old_env
            if old_mock is None:
                os.environ.pop("DOOM_TEST_MOCK_LIVE", None)
            else:
                os.environ["DOOM_TEST_MOCK_LIVE"] = old_mock
            if old_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_key
            get_settings.cache_clear()

    def test_ws_live_handles_multiple_turns_without_closing(self) -> None:
        """Regression: google-genai receive() ends after one turn; the server must restart it."""
        from fastapi.testclient import TestClient
        from backend.core.security import AuthenticatedUser
        from backend.main import create_app

        old_env = os.environ.get("ENV")
        old_mock = os.environ.get("DOOM_TEST_MOCK_LIVE")
        old_key = os.environ.get("GEMINI_API_KEY")

        os.environ["ENV"] = "test"
        os.environ["DOOM_TEST_MOCK_LIVE"] = "0"
        os.environ["GEMINI_API_KEY"] = "AIzaSyTestDummyKeyForUnitCheck1234"
        get_settings.cache_clear()

        fake_session = _FakeLiveSession()
        mock_user = AuthenticatedUser(
            uid="voice_multiturn_user",
            email="multi@example.com",
            email_verified=True,
            name="Multi Turn Tester",
        )

        async def _fake_open_live_session(self, voice_name: str, thinking_mode: str):
            return fake_session

        try:
            app = create_app()
            with patch(
                "backend.api.ws_live.verify_firebase_token",
                return_value=mock_user,
            ), patch.object(
                LiveOrchestrator,
                "open_live_session",
                _fake_open_live_session,
            ):
                client = TestClient(app)
                with client.websocket_connect("/ws/live") as ws:
                    ws.send_json(
                        {
                            "type": "init",
                            "idToken": "mock.firebase.id.token",
                            "voiceName": "Zephyr",
                            "deviceType": "laptop",
                        }
                    )
                    self.assertEqual(ws.receive_json()["type"], "session_ready")

                    for turn, prompt in enumerate(
                        ("first question", "second question"), start=1
                    ):
                        ws.send_json({"type": "text", "text": prompt})
                        received: list[dict] = []
                        for _ in range(12):
                            msg = ws.receive_json()
                            received.append(msg)
                            if msg.get("type") == "turn_complete":
                                break

                        types_seen = [m.get("type") for m in received]
                        self.assertIn(
                            "audio", types_seen, f"turn {turn} produced no audio"
                        )
                        transcript = next(
                            m
                            for m in received
                            if m.get("type") == "output_transcript"
                        )
                        self.assertIn(prompt, transcript["text"])
                        self.assertEqual(types_seen[-1], "turn_complete")

                    self.assertEqual(len(fake_session.client_contents), 2)
        finally:
            if old_env is None:
                os.environ.pop("ENV", None)
            else:
                os.environ["ENV"] = old_env
            if old_mock is None:
                os.environ.pop("DOOM_TEST_MOCK_LIVE", None)
            else:
                os.environ["DOOM_TEST_MOCK_LIVE"] = old_mock
            if old_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_key
            get_settings.cache_clear()

    def test_ws_live_emits_structured_error_on_model_error_and_missing_key(self) -> None:
        from fastapi.testclient import TestClient
        from backend.core.security import AuthenticatedUser
        from backend.main import create_app

        old_env = os.environ.get("ENV")
        old_mock = os.environ.get("DOOM_TEST_MOCK_LIVE")
        old_key = os.environ.get("GEMINI_API_KEY")
        old_google_key = os.environ.get("GOOGLE_API_KEY")

        mock_user = AuthenticatedUser(
            uid="voice_err_user",
            email="err@example.com",
            email_verified=True,
            name="Error Tester",
        )

        async def _failing_open(self, voice_name: str, thinking_mode: str):
            raise RuntimeError("404 models/gemini-3.8-live is not found for API version v1beta")

        try:
            # 1. Missing GEMINI_API_KEY -> MISSING_GEMINI_API_KEY
            os.environ["ENV"] = "test"
            os.environ["DOOM_TEST_MOCK_LIVE"] = "0"
            os.environ["GEMINI_API_KEY"] = ""
            os.environ.pop("GOOGLE_API_KEY", None)
            get_settings.cache_clear()

            app = create_app()
            with patch("backend.api.ws_live.verify_firebase_token", return_value=mock_user):
                client = TestClient(app)
                with client.websocket_connect("/ws/live") as ws:
                    ws.send_json({"type": "init", "idToken": "mock.firebase.id.token"})
                    err = ws.receive_json()
                    self.assertEqual(err["type"], "error")
                    self.assertEqual(err["code"], "MISSING_GEMINI_API_KEY")
                    self.assertIn("GEMINI_API_KEY", err["message"])

            # 2. Invalid model / connection failure -> GEMINI_MODEL_ERROR
            os.environ["GEMINI_API_KEY"] = "AIzaSyTestDummyKeyForUnitCheck1234"
            get_settings.cache_clear()
            app = create_app()
            with patch(
                "backend.api.ws_live.verify_firebase_token",
                return_value=mock_user,
            ), patch.object(
                LiveOrchestrator,
                "open_live_session",
                _failing_open,
            ):
                client = TestClient(app)
                with client.websocket_connect("/ws/live") as ws:
                    ws.send_json({"type": "init", "idToken": "mock.firebase.id.token"})
                    err = ws.receive_json()
                    self.assertEqual(err["type"], "error")
                    self.assertEqual(err["code"], "GEMINI_MODEL_ERROR")
                    self.assertIn("gemini-3.8-live", err["message"])
        finally:
            if old_env is None:
                os.environ.pop("ENV", None)
            else:
                os.environ["ENV"] = old_env
            if old_mock is None:
                os.environ.pop("DOOM_TEST_MOCK_LIVE", None)
            else:
                os.environ["DOOM_TEST_MOCK_LIVE"] = old_mock
            if old_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_key
            if old_google_key is None:
                os.environ.pop("GOOGLE_API_KEY", None)
            else:
                os.environ["GOOGLE_API_KEY"] = old_google_key
            get_settings.cache_clear()


if __name__ == "__main__":
    unittest.main()
