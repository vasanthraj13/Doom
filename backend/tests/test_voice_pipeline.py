from __future__ import annotations

import asyncio
import base64
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.agents import device_agent
from backend.agents.live_orchestrator import LiveOrchestrator, build_live_tool_declarations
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
        while True:
            item = await self._incoming.get()
            if item is None:
                break
            yield item


class VoicePipelineIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_orchestrator_config_and_tool_declarations_valid(self) -> None:
        from google import genai
        from google.genai import types

        captured: dict[str, object] = {}

        class _StubClient:
            def __init__(self, api_key: str) -> None:
                captured["api_key"] = api_key
                self.aio = SimpleNamespace(
                    live=SimpleNamespace(connect=self._connect)
                )

            def _connect(self, model: str, config: types.LiveConnectConfig) -> str:
                captured["model"] = model
                captured["config"] = config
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

        self.assertEqual(captured["model"], "gemini-3.8-live")
        cfg = captured["config"]
        assert isinstance(cfg, types.LiveConnectConfig)
        self.assertIn(types.Modality.AUDIO, cfg.response_modalities or [])
        self.assertGreaterEqual(len(build_live_tool_declarations()), 20)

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
