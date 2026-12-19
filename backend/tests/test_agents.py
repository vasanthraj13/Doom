from __future__ import annotations

import os
import unittest
from unittest.mock import AsyncMock, patch

from backend.agents import device_agent, local_discovery_agent, memory_agent, workspace_agent
from backend.agents.context import SessionContext, active_session_ctx
from backend.db.firestore import repository


class MultiAgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        os.environ["ENV"] = "test"
        self.emitted: list[dict] = []

        async def capture(payload: dict) -> None:
            self.emitted.append(payload)

        self.ctx = SessionContext(
            uid="agent_test_user",
            workspace_token="ya29.test_workspace_token",
            timezone="Asia/Kolkata",
            utc_offset_minutes=330,
            device_type="mobile",
            city="Bengaluru",
            contacts_snapshot=[
                {
                    "id": "ctc_mom",
                    "name": "Amma",
                    "relationship": "Mom",
                    "phone": "+91 98450 11223",
                    "source": "manual",
                },
                {
                    "id": "ctc_rahul",
                    "name": "Rahul Sharma",
                    "phone": "+91 99000 44556",
                    "source": "manual",
                },
            ],
            emitter=capture,
        )
        self._tok = active_session_ctx.set(self.ctx)

    async def asyncTearDown(self) -> None:
        active_session_ctx.reset(self._tok)

    async def test_device_agent_time_and_relationship_call_lookup(self) -> None:
        now = device_agent.get_current_time()
        self.assertEqual(now["timezone"], "Asia/Kolkata")
        self.assertEqual(now["utcOffsetMinutes"], 330)

        call_mom = await device_agent.make_phone_call(contact_name="Mom")
        self.assertTrue(call_mom["dispatched"])
        self.assertEqual(call_mom["command"]["deepLinkUri"], "tel:+919845011223")
        self.assertTrue(any(e.get("type") == "device_dispatch" for e in self.emitted))

        call_rahul = await device_agent.make_phone_call(contact_name="Rahul")
        self.assertTrue(call_rahul["dispatched"])
        self.assertEqual(call_rahul["command"]["deepLinkUri"], "tel:+919900044556")

    async def test_local_discovery_agent_finds_best_shop_and_navigation(self) -> None:
        with patch(
            "backend.services.local_places_service.search_local_places",
            new=AsyncMock(
                return_value={
                    "source": "google_places",
                    "query": "best coffee shop in Bengaluru",
                    "places": [
                        {
                            "name": "Third Wave Coffee Roasters",
                            "address": "Indiranagar 100ft Rd, Bengaluru",
                            "rating": 4.7,
                            "openNow": True,
                            "mapsUri": "https://maps.google.com/?cid=123",
                        }
                    ],
                    "summary": "Top pick is Third Wave Coffee Roasters rated 4.7.",
                }
            ),
        ):
            res = await local_discovery_agent.find_best_local_places(
                query="best coffee shop",
                city="Bengaluru",
                open_now=True,
            )
            self.assertEqual(res["places"][0]["name"], "Third Wave Coffee Roasters")

            nav = await local_discovery_agent.navigate_to_place(
                place_name="Third Wave Coffee Roasters",
                city="Bengaluru",
            )
            self.assertTrue(nav["navigation"]["dispatched"])
            self.assertIn("google.com/maps/dir", nav["navigation"]["deepLinkUri"])

    async def test_workspace_agent_reads_google_doc_and_enforces_confirmation_gate(self) -> None:
        with patch(
            "backend.services.workspace_service.read_google_doc",
            new=AsyncMock(
                return_value={
                    "documentId": "doc_123",
                    "title": "Q4 Plan",
                    "content": "Ship unified FastAPI backend.",
                }
            ),
        ):
            doc = await workspace_agent.read_google_doc("doc_123")
            self.assertEqual(doc["title"], "Q4 Plan")

        # Test denial blocks mutation
        with patch.object(
            self.ctx, "request_confirmation", new=AsyncMock(return_value=False)
        ), patch(
            "backend.services.workspace_service.create_gmail_draft",
            new=AsyncMock(),
        ) as create_draft_mock:
            denied = await workspace_agent.gmail_create_draft(
                to="alice@example.com",
                subject="Status",
                body="Blocked test",
            )
            self.assertTrue(denied["cancelled"])
            create_draft_mock.assert_not_awaited()

        # Test approval executes mutation
        with patch.object(
            self.ctx, "request_confirmation", new=AsyncMock(return_value=True)
        ), patch(
            "backend.services.workspace_service.create_gmail_draft",
            new=AsyncMock(return_value={"draftId": "draft_99"}),
        ) as create_draft_mock:
            approved = await workspace_agent.gmail_create_draft(
                to="alice@example.com",
                subject="Status",
                body="Approved test",
            )
            self.assertTrue(approved["created"])
            self.assertEqual(approved["draft"]["draftId"], "draft_99")
            create_draft_mock.assert_awaited_once()

    async def test_memory_agent_save_recall_delete(self) -> None:
        saved = await memory_agent.remember_user_fact(
            title="Favorite Drink",
            content="South Indian filter coffee",
            category="preference",
        )
        mem_id = saved["memory"]["id"]
        self.assertTrue(any(e.get("type") == "memory_save" for e in self.emitted))

        recalled = await memory_agent.recall_user_memories(query="filter coffee")
        self.assertEqual(recalled["count"], 1)

        deleted = await memory_agent.delete_user_memory(memory_id=mem_id)
        self.assertTrue(deleted["deleted"])
        self.assertTrue(any(e.get("type") == "memory_delete" for e in self.emitted))
        self.assertEqual(len(repository.list_memories(self.ctx.uid)), 0)


if __name__ == "__main__":
    unittest.main()
