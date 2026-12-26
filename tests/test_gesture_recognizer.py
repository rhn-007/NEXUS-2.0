import unittest

from hand_control.gesture_recognizer import Gesture, GestureRecognizer
from hand_control.landmarks import HandLandmarks


def make_hand(extended=(), pinch=False, joined=False, thumb_down=False):
    """Build a simple upright hand for deterministic recognizer tests."""
    extended = set(extended)
    points = [(0.5, 0.5, 0.0) for _ in range(21)]
    points[0] = (0.5, 0.85, 0.0)

    points[2] = (0.37, 0.63, 0.0)
    if "thumb" in extended:
        if thumb_down:
            points[3], points[4] = (0.31, 0.71, 0.0), (0.25, 0.79, 0.0)
        else:
            points[3], points[4] = (0.31, 0.55, 0.0), (0.25, 0.47, 0.0)
    else:
        points[3], points[4] = (0.34, 0.57, 0.0), (0.42, 0.58, 0.0)

    fingers = {
        "index": (5, 6, 7, 8, 0.39),
        "middle": (9, 10, 11, 12, 0.46),
        "ring": (13, 14, 15, 16, 0.53),
        "pinky": (17, 18, 19, 20, 0.60),
    }
    for name, (mcp, pip, dip, tip, x) in fingers.items():
        points[mcp] = (x, 0.63, 0.0)
        if name in extended:
            points[pip] = (x, 0.46, 0.0)
            points[dip] = (x, 0.29, 0.0)
            points[tip] = (x, 0.13, 0.0)
        else:
            points[pip] = (x, 0.46, 0.0)
            points[dip] = (x + 0.10, 0.46, 0.0)
            points[tip] = (x + 0.11, 0.56, 0.0)

    if "index" in extended and "middle" in extended:
        if joined:
            points[12] = (points[8][0] + 0.02, points[8][1], points[8][2])
        else:
            points[12] = (points[8][0] + 0.13, points[8][1], points[8][2])

    if pinch:
        points[3] = (0.40, 0.35, 0.0)
        points[4] = (0.405, 0.15, 0.0)
        points[8] = (0.40, 0.14, 0.0)
        points[12] = (0.41, 0.14, 0.0)

    objects = [
        type("Point", (), {"x": x, "y": y, "z": z})()
        for x, y, z in points
    ]
    return HandLandmarks.from_mediapipe(objects, "Right", 0.95)


class GestureRecognizerTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = GestureRecognizer()

    def test_recognizes_open_palm(self):
        hand = make_hand(("thumb", "index", "middle", "ring", "pinky"))
        self.assertEqual(self.recognizer.recognize(hand).gesture, Gesture.OPEN_PALM)

    def test_recognizes_fist(self):
        self.assertEqual(self.recognizer.recognize(make_hand()).gesture, Gesture.FIST)

    def test_recognizes_point(self):
        self.assertEqual(self.recognizer.recognize(make_hand(("index",))).gesture, Gesture.POINT)

    def test_recognizes_peace_when_two_fingers_are_separated(self):
        self.assertEqual(self.recognizer.recognize(make_hand(("index", "middle"))).gesture, Gesture.PEACE)

    def test_recognizes_two_finger_cursor_when_fingers_are_together(self):
        self.assertEqual(self.recognizer.recognize(make_hand(("index", "middle"), joined=True)).gesture, Gesture.TWO_FINGER_CURSOR)

    def test_recognizes_pinch(self):
        self.assertEqual(self.recognizer.recognize(make_hand(pinch=True)).gesture, Gesture.PINCH)

    def test_pinch_takes_priority_over_two_finger_cursor_pose(self):
        hand = make_hand(("middle",), pinch=True)
        self.assertEqual(self.recognizer.recognize(hand).gesture, Gesture.PINCH)

    def test_two_finger_thumb_index_touch_is_not_a_pinch_without_middle(self):
        hand = make_hand(pinch=True)
        points = list(hand.points)
        points[12] = type(points[12])(0.70, 0.14, points[12].z)
        two_finger_touch = HandLandmarks(tuple(points), "Right", 0.95)
        self.assertNotEqual(self.recognizer.recognize(two_finger_touch).gesture, Gesture.PINCH)


    def test_pinch_ignores_unreliable_landmark_depth(self):
        hand = make_hand(pinch=True)
        points = list(hand.points)
        points[4] = type(points[4])(points[4].x, points[4].y, 0.8)
        points[8] = type(points[8])(points[8].x, points[8].y, -0.8)
        noisy_depth = HandLandmarks(tuple(points), "Right", 0.95)
        self.assertEqual(self.recognizer.recognize(noisy_depth).gesture, Gesture.PINCH)

    def test_pinch_accepts_a_naturally_bent_index_finger(self):
        hand = make_hand(pinch=True)
        points = list(hand.points)
        # A bent index tip can sit close to its MCP while still touching the
        # thumb. This should remain a pinch, not be rejected as a fist.
        points[4] = type(points[4])(0.405, 0.24, points[4].z)
        points[7] = type(points[7])(0.405, 0.34, points[7].z)
        points[8] = type(points[8])(0.400, 0.24, points[8].z)
        points[12] = type(points[12])(0.410, 0.24, points[12].z)
        bent_pinch = HandLandmarks(tuple(points), "Right", 0.95)
        self.assertEqual(self.recognizer.recognize(bent_pinch).gesture, Gesture.PINCH)

    def test_recognizes_thumbs_up(self):
        self.assertEqual(self.recognizer.recognize(make_hand(("thumb",))).gesture, Gesture.THUMBS_UP)

    def test_recognizes_thumbs_down(self):
        self.assertEqual(self.recognizer.recognize(make_hand(("thumb",), thumb_down=True)).gesture, Gesture.THUMBS_DOWN)

    def test_recognizes_three_fingers(self):
        hand = make_hand(("index", "middle", "ring"))
        self.assertEqual(self.recognizer.recognize(hand).gesture, Gesture.THREE_FINGERS)

    def test_recognizes_four_fingers(self):
        hand = make_hand(("index", "middle", "ring", "pinky"))
        self.assertEqual(self.recognizer.recognize(hand).gesture, Gesture.FOUR_FINGERS)

    def test_pinch_uses_separate_close_and_release_thresholds(self):
        recognizer = GestureRecognizer(pinch_ratio_threshold=0.28, pinch_release_ratio_threshold=0.42)
        self.assertEqual(recognizer.recognize(make_hand(pinch=True)).gesture, Gesture.PINCH)
        hand = make_hand(pinch=True)
        points = list(hand.points)
        thumb = points[4]
        points[4] = type(thumb)(0.47, 0.14, thumb.z)
        middle_distance_hand = HandLandmarks(tuple(points), "Right", 0.95)
        self.assertEqual(recognizer.recognize(middle_distance_hand).gesture, Gesture.PINCH)
        fresh = GestureRecognizer(pinch_ratio_threshold=0.28, pinch_release_ratio_threshold=0.42)
        self.assertNotEqual(fresh.recognize(middle_distance_hand).gesture, Gesture.PINCH)

    def test_pinch_hysteresis_resets_after_hand_disappears(self):
        self.recognizer.recognize(make_hand(pinch=True))
        self.recognizer.reset_missing_hands([])
        self.assertFalse(self.recognizer._pinch_active.get("Right", False))

    def test_preserves_handedness_and_confidence_bounds(self):
        result = self.recognizer.recognize(make_hand())
        self.assertEqual(result.handedness, "Right")
        self.assertGreaterEqual(result.confidence, 0.0)
        self.assertLessEqual(result.confidence, 1.0)

    def test_rejects_invalid_input(self):
        with self.assertRaises(TypeError):
            self.recognizer.recognize(object())

    def test_validates_thresholds(self):
        with self.assertRaises(ValueError):
            GestureRecognizer(pinch_ratio_threshold=0.0)
        with self.assertRaises(ValueError):
            GestureRecognizer(thumb_direction_deadzone=0.5)


if __name__ == "__main__":
    unittest.main()
