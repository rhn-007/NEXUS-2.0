import os
import tempfile
import unittest

from memory.database import MemoryDatabase
from memory.store import MemoryStore


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = MemoryDatabase(os.path.join(self.temp_dir.name, "memory.db"))
        self.store = MemoryStore(self.db)

    def tearDown(self):
        self.db.close()
        self.temp_dir.cleanup()

    def test_categories_distinguish_semantic_and_procedural_memory(self):
        fact_id = self.store.create("interest", "robotics")
        preference_id = self.store.create("preference", "concise answers")
        self.assertEqual(self.store.get(fact_id)["category"], "semantic")
        self.assertEqual(self.store.get(preference_id)["category"], "procedural")

    def test_exact_active_duplicates_return_the_existing_identifier(self):
        first = self.store.create("interest", "robotics")
        second = self.store.create("INTEREST", "Robotics")
        self.assertEqual(first, second)
        self.assertEqual(len(self.store.search("robotics")), 1)

    def test_provenance_and_evidence_are_inspectable(self):
        memory_id = self.store.create(
            "project", "NEXUS", provenance="explicit",
            source_type="conversation", source_id="default:42",
            evidence="The user explicitly said they are building NEXUS."
        )
        evidence = self.store.evidence(memory_id)
        self.assertEqual(evidence["provenance"], "explicit")
        self.assertEqual(evidence["source_id"], "default:42")
        self.assertIn("building NEXUS", evidence["evidence"])

    def test_search_can_be_scoped_to_memory_category(self):
        semantic_id = self.store.create("interest", "robotics")
        procedural_id = self.store.create("preference", "robotics examples")
        results = self.store.search("robotics", categories=["procedural"])
        self.assertEqual([item["id"] for item in results], [procedural_id])
        self.assertNotEqual(semantic_id, procedural_id)

    def test_search_accepts_single_category_and_empty_filter_matches_nothing(self):
        semantic_id = self.store.create("interest", "robotics")
        procedural_id = self.store.create("preference", "robotics examples")
        self.assertEqual(
            [item["id"] for item in self.store.search("robotics", categories="semantic")],
            [semantic_id]
        )
        self.assertEqual(self.store.search("robotics", categories=[]), [])
        self.assertNotEqual(semantic_id, procedural_id)

    def test_unknown_category_filter_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.search("robotics", categories=["unknown"])
        with self.assertRaises(ValueError):
            self.store.search("robotics", categories=42)

    def test_correction_evidence_limit_is_enforced(self):
        with self.assertRaises(ValueError):
            self.store.correct(
                "goal", "robotics", "AI research", evidence="x" * 2001
            )

    def test_unsupported_memory_types_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create("goal", "robotics", memory_type="unknown")
        with self.assertRaises(ValueError):
            self.store.correct(
                "goal", "robotics", "AI research", memory_type="unknown"
            )

    def test_invalid_confidence_and_empty_records_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create("", "robotics")
        with self.assertRaises(ValueError):
            self.store.create("interest", "robotics", confidence=1.5)

    def test_correction_supersedes_old_record_and_preserves_history(self):
        old_id = self.store.create("goal", "robotics", evidence="Earlier statement")
        self.assertTrue(self.store.correct(
            "goal", "robotics", "AI research",
            source_type="conversation", evidence="I meant AI research, not robotics."
        ))
        self.assertIsNone(self.store.get(old_id))
        old = self.store.get(old_id, include_inactive=True)
        self.assertEqual(old["status"], "superseded")
        self.assertIsNotNone(old["superseded_by_id"])
        replacement = self.store.get(old["superseded_by_id"])
        self.assertEqual(replacement["value"], "AI research")
        self.assertEqual(replacement["provenance"], "user_correction")
        self.assertEqual(replacement["source_type"], "conversation")
        self.assertEqual(replacement["evidence"], "I meant AI research, not robotics.")

    def test_correction_is_scoped_to_the_requested_category(self):
        semantic_old = self.store.create(
            "goal", "robotics", category="semantic"
        )
        procedural_old = self.store.create(
            "goal", "robotics", category="procedural"
        )
        # The public store API infers the normal semantic category from
        # this key, so the procedural record with the same key/value survives.
        self.assertTrue(self.store.correct(
            "goal", "robotics", "AI research"
        ))
        self.assertEqual(
            self.store.get(semantic_old, include_inactive=True)["status"],
            "superseded"
        )
        self.assertEqual(self.store.get(procedural_old)["status"], "active")
        replacement_id = self.store.get(
            self.store.get(semantic_old, include_inactive=True)["superseded_by_id"]
        )["id"]
        self.assertEqual(self.store.get(replacement_id)["category"], "semantic")
        self.assertEqual(self.store.get(procedural_old)["value"], "robotics")

    def test_correction_does_not_reuse_replacement_from_another_category(self):
        semantic_old = self.store.create(
            "goal", "robotics", category="semantic"
        )
        procedural_replacement = self.store.create(
            "goal", "AI research", category="procedural"
        )
        self.assertTrue(self.store.correct(
            "goal", "robotics", "AI research", category="semantic"
        ))
        old = self.store.get(semantic_old, include_inactive=True)
        semantic_replacement = self.store.get(old["superseded_by_id"])
        self.assertNotEqual(semantic_replacement["id"], procedural_replacement)
        self.assertEqual(semantic_replacement["category"], "semantic")
        self.assertEqual(self.store.get(procedural_replacement)["category"], "procedural")

    def test_case_only_correction_is_a_safe_no_op(self):
        memory_id = self.store.create("goal", "robotics")
        self.assertFalse(self.store.correct("goal", "robotics", "Robotics"))
        active = self.store.get(memory_id)
        self.assertIsNotNone(active)
        self.assertEqual(active["status"], "active")
        self.assertIsNone(active["superseded_by_id"])
        self.assertEqual(
            [item["id"] for item in self.store.search("robotics")],
            [memory_id]
        )

    def test_correction_reuses_existing_replacement_without_self_link(self):
        old_id = self.store.create("goal", "robotics")
        replacement_id = self.store.create("goal", "AI research")
        self.assertTrue(self.store.correct("goal", "robotics", "AI research"))
        self.assertIsNone(self.store.get(old_id))
        self.assertEqual(self.store.get(old_id, include_inactive=True)["superseded_by_id"], replacement_id)
        self.assertEqual(self.store.get(replacement_id)["value"], "AI research")
        self.assertEqual(self.store.get(replacement_id)["provenance"], "user_correction")

    def test_reused_replacement_records_the_latest_correction_evidence(self):
        old_id = self.store.create(
            "goal", "robotics", evidence="Original goal statement"
        )
        replacement_id = self.store.create(
            "goal", "AI research", evidence="Earlier mention of AI research"
        )
        self.assertTrue(self.store.correct(
            "goal", "robotics", "AI research",
            source_type="conversation",
            source_id="default:91",
            evidence="I meant AI research, not robotics."
        ))
        old = self.store.get(old_id, include_inactive=True)
        replacement = self.store.get(replacement_id)
        self.assertEqual(old["evidence"], "Original goal statement")
        self.assertEqual(old["superseded_by_id"], replacement_id)
        self.assertEqual(replacement["provenance"], "user_correction")
        self.assertEqual(replacement["source_type"], "conversation")
        self.assertEqual(replacement["source_id"], "default:91")
        self.assertEqual(replacement["evidence"], "I meant AI research, not robotics.")

    def test_legacy_reads_exclude_superseded_records(self):
        old_id = self.store.create("goal", "robotics")
        self.store.correct("goal", "robotics", "AI research")
        self.assertNotIn(("goal", "robotics"), [
            (row["key"], row["value"]) for row in self.db.get_facts()
        ])
        self.assertNotIn(old_id, [row["id"] for row in self.db.get_fact_records()])

    def test_delete_removes_record_relationships_and_dangling_correction_links(self):
        first = self.store.create("goal", "robotics")
        replacement = self.store.create("goal", "AI research")
        self.assertTrue(self.store.correct("goal", "robotics", "AI research"))
        # Add a relationship involving the active replacement.
        other = self.store.create("project", "NEXUS")
        self.db.create_memory_relationship(replacement, other, "related_to")
        self.assertTrue(self.store.delete(replacement))
        old = self.store.get(first, include_inactive=True)
        self.assertEqual(old["status"], "superseded")
        self.assertIsNone(old["superseded_by_id"])
        self.assertEqual(self.db.get_memory_relationships(), [])

    def test_delete_matching_clears_links_to_removed_replacements(self):
        old_id = self.store.create("goal", "robotics")
        replacement_id = self.store.create("goal", "AI research")
        self.assertTrue(self.store.correct("goal", "robotics", "AI research"))
        self.assertEqual(
            self.store.delete_matching(key="goal", value="AI research"),
            1
        )
        old = self.store.get(old_id, include_inactive=True)
        self.assertIsNone(old["superseded_by_id"])
        self.assertIsNone(self.store.get(replacement_id))


if __name__ == "__main__":
    unittest.main()
