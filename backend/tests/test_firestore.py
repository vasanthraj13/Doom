from __future__ import annotations

import builtins
import unittest
from unittest.mock import patch

from backend.db.firestore import FirestoreRepository


class FirestoreRepositoryTests(unittest.TestCase):
    def test_production_mode_fails_fast_when_firestore_client_unavailable(self) -> None:
        repo = FirestoreRepository(env="production")
        real_import = builtins.__import__

        def failing_import(name: str, *args, **kwargs):
            if name == "google.cloud" or name.startswith("google.cloud."):
                raise RuntimeError("Missing GCP credentials in container")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=failing_import):
            with self.assertRaises(RuntimeError) as ctx:
                repo.startup_check()
            self.assertIn("Cloud Firestore initialization failed", str(ctx.exception))

    def test_inmemory_fallback_isolated_per_tenant_only_in_test_mode(self) -> None:
        repo = FirestoreRepository(env="test")
        repo.startup_check()

        mem_a = repo.save_memory(
            uid="user_alpha",
            title="Coffee",
            content="Filter coffee without sugar",
            category="preference",
        )
        repo.save_contact(
            uid="user_alpha",
            name="Lakshmi",
            relationship="Mom",
            phone="+919876543210",
        )
        repo.save_reminder(
            uid="user_alpha",
            label="Morning call",
            kind="alarm",
            scheduled_at_iso="2026-11-16T07:00:00+05:30",
        )

        # Tenant isolation checks
        self.assertEqual(len(repo.list_memories("user_alpha")), 1)
        self.assertEqual(len(repo.list_memories("user_beta")), 0)
        self.assertFalse(repo.delete_memory("user_beta", mem_a.id))
        self.assertEqual(len(repo.find_contacts("user_alpha", "Mom")), 1)
        self.assertEqual(len(repo.find_contacts("user_beta", "Mom")), 0)
        self.assertEqual(len(repo.list_reminders("user_alpha")), 1)
        self.assertEqual(len(repo.list_reminders("user_beta")), 0)


if __name__ == "__main__":
    unittest.main()
