import tempfile
import unittest
from pathlib import Path

from hand_control.gesture_library import ALLOWED_ACTIONS, GestureLibrary
from hand_control.trajectory import TrajectoryEncoder, sequence_similarity


class TrajectoryEncoderTests(unittest.TestCase):
    def test_encodes_horizontal_and_vertical_paths(self):
        encoder = TrajectoryEncoder(minimum_step=0.005)
        self.assertEqual(
            encoder.encode([(0.1, 0.5), (0.3, 0.5), (0.6, 0.5), (0.9, 0.5)]),
            "E",
        )
        self.assertEqual(
            encoder.encode([(0.5, 0.1), (0.5, 0.3), (0.5, 0.6), (0.5, 0.9)]),
            "S",
        )

    def test_collapses_repeated_directions_and_keeps_turns(self):
        encoder = TrajectoryEncoder(minimum_step=0.005)
        sequence = encoder.encode([
            (0.1, 0.1), (0.3, 0.1), (0.6, 0.1),
            (0.6, 0.4), (0.6, 0.8),
        ])
        self.assertEqual(sequence, "E-S")

    def test_ignores_tiny_and_invalid_paths(self):
        encoder = TrajectoryEncoder()
        self.assertEqual(encoder.encode([(0.5, 0.5), (0.501, 0.5)]), "")
        self.assertEqual(encoder.encode([(float("nan"), 0.2)]), "")

    def test_similarity_is_exact_for_matching_sequences(self):
        self.assertEqual(sequence_similarity("E-S-W", "E-S-W"), 1.0)
        self.assertLess(sequence_similarity("E-S-W", "N"), 1.0)


class GestureLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.library = GestureLibrary(Path(self.temp.name) / "gestures.json")

    def test_add_list_update_delete_profiles(self):
        profile = self.library.add("Scroll down", "E-S", "scroll_down")
        self.assertEqual(profile["action_id"], "scroll_down")
        self.assertEqual(self.library.list_profiles(), [profile])

        updated = self.library.update(
            "Scroll down", new_name="Scroll page", action_id="scroll_up"
        )
        self.assertEqual(updated["name"], "Scroll page")
        self.assertTrue(self.library.delete("Scroll page"))
        self.assertFalse(self.library.delete("Scroll page"))

    def test_rejects_unsafe_actions_and_invalid_sequences(self):
        with self.assertRaises(ValueError):
            self.library.add("Run command", "E-S", "shell")
        with self.assertRaises(ValueError):
            self.library.add("Bad path", "E-UNKNOWN", "scroll_up")
        self.assertEqual(ALLOWED_ACTIONS, {"scroll_up", "scroll_down"})

    def test_rejects_duplicate_names_and_sequences(self):
        self.library.add("One", "E-S", "scroll_down")
        with self.assertRaises(ValueError):
            self.library.add("one", "N-W", "scroll_up")
        with self.assertRaises(ValueError):
            self.library.add("Two", "E-S", "scroll_up")

    def test_matches_known_sequence_and_rejects_ambiguous_or_unknown(self):
        down = "E-S-E-S-E-S-E-S"
        up = "E-S-E-S-E-S-E-W"
        self.library.add("Down", down, "scroll_down")
        self.assertEqual(self.library.match(down)["name"], "Down")
        self.assertIsNone(self.library.match("N"))
        self.library.add("Up", up, "scroll_up")
        # Both saved paths are equally close to this near-match, so NEXUS
        # must refuse to guess which action the user intended.
        self.assertIsNone(self.library.match("E-S-E-S-E-S-E-N"))

    def test_persists_profiles_across_instances(self):
        self.library.add("Right", "E", "scroll_down")
        second = GestureLibrary(self.library.path)
        self.assertEqual(second.list_profiles()[0]["name"], "Right")


if __name__ == "__main__":
    unittest.main()
