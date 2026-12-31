import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory.database import MemoryDatabase
from memory.detector import MemoryDetector


def facts(text):
    return [(m["key"], m["value"]) for m in MemoryDetector().detect(text)]


class NameDetection(unittest.TestCase):
    def test_real_names_are_kept(self):
        self.assertEqual(facts("my name is Rohan"), [("name", "rohan")])
        self.assertEqual(facts("i'm Rohan"), [("name", "rohan")])
        self.assertEqual(facts("hello I'm Sam, nice to meet you"), [("name", "sam")])

    def test_states_are_not_names(self):
        for text in ["i am tired", "i'm hungry", "i am a student", "i'm working on it",
                     "i am sorry", "i'm learning python", "i am going home"]:
            self.assertNotIn("name", [k for k, _ in facts(text)], text)

    def test_nonsense_after_my_name_is(self):
        for text in ["my name is not important", "my name is what"]:
            self.assertEqual(facts(text), [], text)

    def test_relationship_description_is_not_mistaken_for_project_name(self):
        self.assertNotIn(
            "project",
            [key for key, _value in facts(
                "My NEXUS project is related to robotics."
            )]
        )

    def test_call_me_later_is_not_a_name(self):
        self.assertEqual(facts("call me later"), [])


class FavouriteCorrections(unittest.TestCase):
    def test_favourite_correction_preserves_the_old_value_for_supersession(self):
        detected = MemoryDetector().detect(
            "I no longer prefer The Weeknd as my favourite singer. "
            "My new favourite is Ed Sheeran."
        )
        self.assertIn(
            {
                "key": "singer",
                "value": "Ed Sheeran",
                "replaces": "The Weeknd"
            },
            detected
        )

    def test_changed_favourite_phrase_marks_the_previous_value(self):
        detected = MemoryDetector().detect(
            "I've changed my favourite music artist from The Weeknd to Ed Sheeran."
        )
        self.assertIn(
            {
                "key": "singer",
                "value": "Ed Sheeran",
                "replaces": "The Weeknd"
            },
            detected
        )


class NotStatements(unittest.TestCase):
    def test_questions_store_nothing(self):
        for text in ["do i like pizza", "who am i", "what is python",
                     "are you working on a project?", "is my name rohan"]:
            self.assertEqual(facts(text), [], text)

    def test_forget_stores_nothing(self):
        self.assertEqual(facts("forget that i like pizza"), [])

    def test_facts_inside_a_forget_request_are_not_saved(self):
        for text in [
            "Please forget that I like pizza.",
            "I want you to forget that I like pizza.",
            "Can you forget that I enjoy chess?",
        ]:
            self.assertEqual(facts(text), [], text)

    def test_python_is_only_stored_when_it_is_about_him(self):
        self.assertEqual(facts("what is the best python library"), [])
        self.assertEqual(facts("python is a snake"), [])
        self.assertEqual(facts("i use python for coding"), [("coding", "python")])

    def test_ordinary_statements_still_work(self):
        self.assertEqual(facts("i like pizza"), [("interest", "pizza")])
        self.assertEqual(facts("my favorite colour is blue"), [("colour", "blue")])


class FailedWritesDoNotKeepTheDatabaseLocked(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "t.db")
        self.first = MemoryDatabase(self.path)
        self.second = sqlite3.connect(self.path, timeout=0.3)

    def tearDown(self):
        self.first.close()
        self.second.close()
        self.dir.cleanup()

    def second_can_write(self):
        self.second.execute("INSERT INTO memories (key, value, type, created_at) "
                            "VALUES ('k', 'v', 'fact', 'now')")
        self.second.commit()

    def test_a_failed_insert_releases_the_lock(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.first.insert("key", None)  # value is NOT NULL
        self.second_can_write()

    def test_a_duplicate_knowledge_row_releases_the_lock(self):
        args = dict(topic="t", title="same", content="same body")
        self.first.insert_knowledge(**args)
        self.assertIsNone(self.first.insert_knowledge(**args))
        self.second_can_write()


class NoDuplicateFacts(unittest.TestCase):
    def test_the_same_fact_is_stored_once(self):
        from memory.memory_manager import MemoryManager
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            try:
                manager = MemoryManager()
                self.assertTrue(manager.process_memory("i like pizza"))
                self.assertFalse(manager.process_memory("I like pizza"))
                rows = [tuple(row) for row in manager.db.get_facts()]
                self.assertEqual(rows.count(("interest", "pizza")), 1)
                manager.db.close()
            finally:
                os.chdir(old)

    def test_remember_updates_single_value_with_supersession(self):
        from memory.memory_manager import MemoryManager

        old = os.getcwd()
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            manager = None
            try:
                manager = MemoryManager()
                manager.remember("study_time", "morning")
                manager.remember("study_time", "night")
                rows = manager.db.connection.execute(
                    "SELECT value, status FROM memories "
                    "WHERE key = 'study_time' ORDER BY id"
                ).fetchall()
                self.assertEqual(
                    [(row["value"], row["status"]) for row in rows],
                    [("morning", "superseded"), ("night", "active")]
                )
            finally:
                if manager is not None:
                    manager.db.close()
                os.chdir(old)

    def test_remember_keeps_multi_value_interests_additive(self):
        from memory.memory_manager import MemoryManager

        old = os.getcwd()
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            manager = None
            try:
                manager = MemoryManager()
                manager.remember("interest", "robotics")
                manager.remember("interest", "badminton")
                rows = manager.db.connection.execute(
                    "SELECT value, status FROM memories "
                    "WHERE key = 'interest' ORDER BY id"
                ).fetchall()
                self.assertEqual(
                    [(row["value"], row["status"]) for row in rows],
                    [("robotics", "active"), ("badminton", "active")]
                )
            finally:
                if manager is not None:
                    manager.db.close()
                os.chdir(old)

    def test_new_correction_is_saved_when_old_value_was_not_stored(self):
        from memory.memory_manager import MemoryManager

        old = os.getcwd()
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            manager = None
            try:
                manager = MemoryManager()
                self.assertTrue(manager.process_memory(
                    "I used to prefer short answers, but now I prefer detailed answers."
                ))
                self.assertEqual(
                    manager._facts_by_key().get("preference"),
                    ["detailed answers"]
                )
                rows = manager.db.connection.execute(
                    "SELECT value, provenance, status FROM memories "
                    "WHERE key = 'preference' ORDER BY id"
                ).fetchall()
                self.assertEqual(
                    [(row["value"], row["provenance"], row["status"]) for row in rows],
                    [("detailed answers", "user_correction", "active")]
                )
            finally:
                if manager is not None:
                    manager.db.close()
                os.chdir(old)


class AtomicMemoryReplacement(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = MemoryDatabase(os.path.join(self.dir.name, "memory.db"))

    def tearDown(self):
        self.db.close()
        self.dir.cleanup()

    def test_replacement_does_not_duplicate_an_already_existing_new_value(self):
        self.db.insert("preference", "concise explanations", "fact")
        self.db.insert("preference", "detailed explanations", "fact")

        self.assertTrue(
            self.db.replace_memory(
                "preference",
                "concise explanations",
                "detailed explanations"
            )
        )

        facts = [tuple(row) for row in self.db.get_facts()]
        self.assertNotIn(("preference", "concise explanations"), facts)
        self.assertEqual(
            facts.count(("preference", "detailed explanations")),
            1
        )

    def test_replacement_changes_only_the_exact_memory_value(self):
        self.db.insert("preference", "concise explanations", "fact")
        self.db.insert("preference", "short answers", "fact")
        self.db.insert("interest", "concise explanations", "fact")

        self.assertTrue(
            self.db.replace_memory(
                "preference",
                "concise explanations",
                "detailed explanations"
            )
        )

        facts = [tuple(row) for row in self.db.get_facts()]
        self.assertNotIn(("preference", "concise explanations"), facts)
        self.assertIn(("preference", "detailed explanations"), facts)
        self.assertIn(("preference", "short answers"), facts)
        self.assertIn(("interest", "concise explanations"), facts)


if __name__ == "__main__":
    unittest.main()
