import unittest
from types import SimpleNamespace

from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.runtime import GestureStabilizer, hands_from_result


def sample_landmarks():
    return [
        SimpleNamespace(x=float(i) / 21, y=float(i) / 42, z=0.0)
        for i in range(21)
    ]


def detection(side, gesture):
    return GestureDetection(gesture, side, 0.85, {})


class RuntimeConversionTests(unittest.TestCase):
    def test_converts_mediapipe_result_and_handedness(self):
        result = SimpleNamespace(
            hand_landmarks=[sample_landmarks()],
            handedness=[[SimpleNamespace(category_name="Right", score=0.93)]],
        )
        hands = hands_from_result(result)
        self.assertEqual(len(hands), 1)
        self.assertEqual(hands[0].handedness, "Right")
        self.assertAlmostEqual(hands[0].handedness_score, 0.93)
        self.assertEqual(len(hands[0].points), 21)

    def test_missing_handedness_falls_back_to_unknown(self):
        result = SimpleNamespace(hand_landmarks=[sample_landmarks()], handedness=[])
        hand = hands_from_result(result)[0]
        self.assertEqual(hand.handedness, "Unknown")
        self.assertEqual(hand.handedness_score, 0.0)

    def test_empty_result_returns_no_hands(self):
        self.assertEqual(hands_from_result(None), [])


class GestureStabilizerTests(unittest.TestCase):
    def test_requires_consecutive_frames(self):
        stabilizer = GestureStabilizer(required_frames=3)
        pose = detection("Right", Gesture.OPEN_PALM)
        self.assertEqual(stabilizer.update([pose])[0].gesture, Gesture.UNKNOWN)
        self.assertEqual(stabilizer.update([pose])[0].gesture, Gesture.UNKNOWN)
        self.assertEqual(stabilizer.update([pose])[0].gesture, Gesture.OPEN_PALM)

    def test_pose_change_must_stabilize_again(self):
        stabilizer = GestureStabilizer(required_frames=2)
        stabilizer.update([detection("Right", Gesture.POINT)])
        stable = stabilizer.update([detection("Right", Gesture.POINT)])[0]
        self.assertEqual(stable.gesture, Gesture.POINT)
        changed = stabilizer.update([detection("Right", Gesture.PEACE)])[0]
        self.assertEqual(changed.gesture, Gesture.UNKNOWN)
        self.assertEqual(
            stabilizer.update([detection("Right", Gesture.PEACE)])[0].gesture,
            Gesture.PEACE,
        )

    def test_hands_are_stabilized_independently(self):
        stabilizer = GestureStabilizer(required_frames=2)
        first = [detection("Left", Gesture.FIST), detection("Right", Gesture.POINT)]
        stabilizer.update(first)
        output = stabilizer.update(first)
        self.assertEqual(output[0].gesture, Gesture.FIST)
        self.assertEqual(output[1].gesture, Gesture.POINT)

    def test_disappearing_hand_clears_state(self):
        stabilizer = GestureStabilizer(required_frames=2)
        pose = detection("Right", Gesture.PEACE)
        stabilizer.update([pose])
        stabilizer.update([pose])
        self.assertEqual(stabilizer.update([]), [])
        self.assertEqual(stabilizer.update([pose])[0].gesture, Gesture.UNKNOWN)

    def test_validates_frame_count(self):
        with self.assertRaises(ValueError):
            GestureStabilizer(required_frames=0)


if __name__ == "__main__":
    unittest.main()
