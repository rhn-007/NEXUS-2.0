import unittest

from hand_control.landmarks import HandLandmarks


class HandLandmarkTests(unittest.TestCase):
    def make_hand(self):
        # Twenty-one non-degenerate normalized points.
        points = [(0.4 + i * 0.001, 0.5 + i * 0.002, 0.0) for i in range(21)]
        return HandLandmarks.from_mediapipe(
            [type("Point", (), {"x": x, "y": y, "z": z})()
             for x, y, z in points],
            "Left",
            0.92,
        )

    def test_converts_mediapipe_points_and_metadata(self):
        hand = self.make_hand()
        self.assertEqual(len(hand.points), 21)
        self.assertEqual(hand.handedness, "Left")
        self.assertAlmostEqual(hand.handedness_score, 0.92)

    def test_distance_is_non_negative(self):
        hand = self.make_hand()
        self.assertGreaterEqual(hand.distance(0, 1), 0.0)

    def test_joint_angle_is_bounded(self):
        hand = self.make_hand()
        angle = hand.joint_angle(0, 1, 2)
        self.assertGreaterEqual(angle, 0.0)
        self.assertLessEqual(angle, 180.0)

    def test_requires_exactly_21_points(self):
        with self.assertRaises(ValueError):
            HandLandmarks.from_mediapipe([])

    def test_rejects_unknown_finger(self):
        with self.assertRaises(ValueError):
            self.make_hand().finger_extension("other")


if __name__ == "__main__":
    unittest.main()
