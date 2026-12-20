import unittest

from hand_control.landmarks import HandLandmarks, Landmark
from hand_control.motion_recognizer import SwipeDirection, SwipeRecognizer


def make_hand(x, y, side="Right"):
    points = [Landmark(x, y, 0.0) for _ in range(21)]
    # Palm-center landmarks are used by the recognizer.
    for index, ox, oy in ((0, 0, 0), (5, -0.02, -0.01), (9, 0, -0.02),
                          (13, 0.02, -0.01), (17, 0.04, 0)):
        points[index] = Landmark(x + ox, y + oy, 0.0)
    return HandLandmarks(points=tuple(points), handedness=side, handedness_score=1.0)


class SwipeRecognizerTests(unittest.TestCase):
    def sample(self, recognizer, start, end, expected, side="Right"):
        self.assertIsNone(recognizer.update(make_hand(*start, side), now=0.0))
        self.assertEqual(
            recognizer.update(make_hand(*end, side), now=0.20), expected
        )

    def test_detects_all_four_directions(self):
        cases = (
            ((0.3, 0.4), (0.55, 0.4), SwipeDirection.RIGHT),
            ((0.6, 0.4), (0.35, 0.4), SwipeDirection.LEFT),
            ((0.4, 0.6), (0.4, 0.35), SwipeDirection.UP),
            ((0.4, 0.3), (0.4, 0.55), SwipeDirection.DOWN),
        )
        for start, end, direction in cases:
            with self.subTest(direction=direction):
                self.sample(SwipeRecognizer(), start, end, direction)

    def test_rejects_small_movement(self):
        recognizer = SwipeRecognizer()
        recognizer.update(make_hand(0.3, 0.4), now=0.0)
        self.assertIsNone(recognizer.update(make_hand(0.38, 0.4), now=0.2))

    def test_rejects_diagonal_movement(self):
        recognizer = SwipeRecognizer()
        recognizer.update(make_hand(0.2, 0.2), now=0.0)
        self.assertIsNone(recognizer.update(make_hand(0.45, 0.45), now=0.2))

    def test_rejects_too_fast_and_too_slow_motion(self):
        fast = SwipeRecognizer()
        fast.update(make_hand(0.2, 0.4), now=0.0)
        self.assertIsNone(fast.update(make_hand(0.5, 0.4), now=0.02))
        slow = SwipeRecognizer()
        slow.update(make_hand(0.2, 0.4), now=0.0)
        self.assertIsNone(slow.update(make_hand(0.5, 0.4), now=0.9))

    def test_one_event_per_swipe_and_cooldown(self):
        recognizer = SwipeRecognizer(cooldown=0.5)
        recognizer.update(make_hand(0.2, 0.4), now=0.0)
        self.assertEqual(recognizer.update(make_hand(0.45, 0.4), now=0.2), SwipeDirection.RIGHT)
        self.assertIsNone(recognizer.update(make_hand(0.7, 0.4), now=0.3))
        self.assertIsNone(recognizer.update(make_hand(0.8, 0.4), now=0.6))

    def test_hands_have_independent_histories(self):
        recognizer = SwipeRecognizer()
        recognizer.update(make_hand(0.2, 0.4, "Right"), now=0.0)
        recognizer.update(make_hand(0.7, 0.4, "Left"), now=0.0)
        self.assertEqual(
            recognizer.update(make_hand(0.45, 0.4, "Right"), now=0.2),
            SwipeDirection.RIGHT,
        )
        self.assertEqual(
            recognizer.update(make_hand(0.45, 0.4, "Left"), now=0.2),
            SwipeDirection.LEFT,
        )

    def test_missing_hand_state_is_cleared(self):
        recognizer = SwipeRecognizer()
        recognizer.update(make_hand(0.2, 0.4), now=0.0)
        recognizer.reset_missing_hands([])
        self.assertEqual(len(recognizer._states), 0)

    def test_invalid_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            SwipeRecognizer(min_displacement=0)
        with self.assertRaises(ValueError):
            SwipeRecognizer(min_duration=0.7, max_duration=0.7)


if __name__ == "__main__":
    unittest.main()
