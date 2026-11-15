from __future__ import annotations

import base64
import json
import os
import unittest
from unittest.mock import AsyncMock, patch


class WsLiveTests(unittest.TestCase):
    def test_pydantic_ws_frame_rejects_malformed_base64_and_oversized_frames(self) -> None:
        try:
            from pydantic import ValidationError
            from backend.core.schemas import (
                MAX_AUDIO_BASE64_BYTES,
                WsAudioFrame,
                WsClientFrameAdapter,
            )
        except ImportError:
            self.skipTest("pydantic not installed in current Python environment")

        # Valid 16kHz PCM frame
        valid_b64 = base64.b64encode(b"\x00\x01" * 160).decode("ascii")
        parsed = WsClientFrameAdapter.validate_python({"type": "audio", "audio": valid_b64})
        self.assertIsInstance(parsed, WsAudioFrame)

        # Malformed base64 rejected
        with self.assertRaises(ValidationError):
            WsClientFrameAdapter.validate_python({"type": "audio", "audio": "not@valid!base64"})

        # Oversized audio frame rejected
        oversized = "A" * (MAX_AUDIO_BASE64_BYTES + 8)
        with self.assertRaises(ValidationError):
            WsClientFrameAdapter.validate_python({"type": "audio", "audio": oversized})

    def test_ws_handshake_and_confirmation_approval_flow(self) -> None:
        try:
            from fastapi.testclient import TestClient
            from backend.config import get_settings
            from backend.core.security import AuthenticatedUser
            from backend.main import create_app
        except ImportError:
            self.skipTest("fastapi/pydantic not installed in current Python environment")

        old_env = os.environ.get("ENV")
        old_mock = os.environ.get("DOOM_TEST_MOCK_LIVE")
        os.environ["ENV"] = "test"
        os.environ["DOOM_TEST_MOCK_LIVE"] = "1"
        get_settings.cache_clear()

        try:
            app = create_app()
            mock_user = AuthenticatedUser(
                uid="ws_user_1",
                email="ws@example.com",
                email_verified=True,
                name="WS Tester",
            )
            with patch(
                "backend.api.ws_live.verify_firebase_token",
                return_value=mock_user,
            ), patch(
                "backend.services.workspace_service.create_gmail_draft",
                new=AsyncMock(return_value={"draftId": "draft_ws_ok"}),
            ):
                client = TestClient(app)
                with client.websocket_connect("/ws/live") as ws:
                    ws.send_json(
                        {
                            "type": "init",
                            "idToken": "mock.firebase.id.token",
                            "workspaceToken": "ya29.mock_ws_token",
                            "voiceName": "Zephyr",
                            "deviceType": "laptop",
                        }
                    )
                    ready = ws.receive_json()
                    self.assertEqual(ready["type"], "session_ready")

                    # Trigger a confirmation-gated Workspace tool over WS
                    ws.send_json(
                        {
                            "type": "text",
                            "text": "__tool__:"
                            + json.dumps(
                                {
                                    "name": "gmail_create_draft",
                                    "args": {
                                        "to": "bob@example.com",
                                        "subject": "Test",
                                        "body": "Hello Bob",
                                    },
                                }
                            ),
                        }
                    )

                    route_msg = ws.receive_json()
                    self.assertEqual(route_msg["type"], "agent_route")

                    confirm_req = ws.receive_json()
                    self.assertEqual(confirm_req["type"], "confirm_action")
                    call_id = confirm_req["callId"]

                    ws.send_json(
                        {
                            "type": "confirm_action_result",
                            "callId": call_id,
                            "approved": True,
                        }
                    )

                    # Expect agent_route + output_transcript containing draft_ws_ok + turn_complete
                    seen = [ws.receive_json(), ws.receive_json(), ws.receive_json()]
                    transcript = next(m for m in seen if m.get("type") == "output_transcript")
                    self.assertIn("draft_ws_ok", transcript["text"])
        finally:
            if old_env is None:
                os.environ.pop("ENV", None)
            else:
                os.environ["ENV"] = old_env
            if old_mock is None:
                os.environ.pop("DOOM_TEST_MOCK_LIVE", None)
            else:
                os.environ["DOOM_TEST_MOCK_LIVE"] = old_mock
            get_settings.cache_clear()


if __name__ == "__main__":
    unittest.main()
