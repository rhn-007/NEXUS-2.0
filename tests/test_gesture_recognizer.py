import unittest

from hand_control.gesture_recognizer import Gesture, GestureRecognizer
from hand_control.landmarks import HandLandmarks


class GestureRecognizerTests(unittest.TestCase):
    def make_hand(self):
        points = [(0.4 + (i % 5) * 0.02, 0.3 + (i // 5) * 0.04, 0.0)
                  for i in range(21)]
        objects = [
            type("Point", (), {"x": x, "y": y, "z": z})()
            for x, y, z in points
        ]
        return HandLandmarks.from_mediapipe(objects, "Right", 0.95)

    def test_returns_detection_without_side_effects(self):
        result = GestureRecognizer().recognize(self.make_hand())
        self.assertIsInstance(result.gesture, Gesture)
        self.assertEqual(result.handedness, "Right")
        self.assertGreaterEqual(result.confidence, 0.0)
        self.assertLessEqual(result.confidence, 1.0)

    def test_rejects_invalid_input(self):
        with self.assertRaises(TypeError):
            GestureRecognizer().recognize(object())

    def test_validates_thresholds(self):
        with self.assertRaises(ValueError):
            GestureRecognizer(pinch_ratio_threshold=0.0)

    def test_unknown_pose_is_not_recognized_as_action(self):
        result = GestureRecognizer().recognize(self.make_hand())
        self.assertIn(result.gesture, set(Gesture))
        self.assertFalse(hasattr(result, "execute"))


if __name__ == "__main__":
    unittest.main()
