import unittest

from hand_control.landmarks import HandLandmarks


def point_objects(points):
    return [type("Point", (), {"x": x, "y": y, "z": z})()
            for x, y, z in points]


class HandLandmarkTests(unittest.TestCase):
    def make_hand(self):
        points = [(0.5, 0.5, 0.0) for _ in range(21)]
        points[0] = (0.5, 0.85, 0.0)
        return HandLandmarks.from_mediapipe(
            point_objects(points), "Left", 0.92
        )

    def test_converts_mediapipe_points_and_metadata(self):
        hand = self.make_hand()
        self.assertEqual(len(hand.points), 21)
        self.assertEqual(hand.handedness, "Left")
        self.assertAlmostEqual(hand.handedness_score, 0.92)

    def test_distance_is_non_negative(self):
        self.assertGreaterEqual(self.make_hand().distance(0, 1), 0.0)

    def test_straight_joint_has_180_degree_angle(self):
        points = [(0.0, 0.0, 0.0) for _ in range(21)]
        points[5], points[6], points[7] = (
            (0.2, 0.6, 0.0), (0.2, 0.4, 0.0), (0.2, 0.2, 0.0)
        )
        hand = HandLandmarks.from_mediapipe(point_objects(points))
        self.assertAlmostEqual(hand.joint_angle(5, 6, 7), 180.0)

    def test_requires_exactly_21_points(self):
        with self.assertRaises(ValueError):
            HandLandmarks.from_mediapipe([])

    def test_rejects_unknown_finger(self):
        with self.assertRaises(ValueError):
            self.make_hand().finger_extension("other")


if __name__ == "__main__":
    unittest.main()
