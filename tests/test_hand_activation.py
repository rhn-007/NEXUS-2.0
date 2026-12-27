import unittest

from hand_control.activation import GestureActivation
from hand_control.gesture_recognizer import Gesture, GestureDetection


def pose(gesture, side="Right"):
    return GestureDetection(gesture, side, 0.9, {})


class GestureActivationTests(unittest.TestCase):
    def setUp(self):
        self.gate = GestureActivation(
            hold_seconds=5.0,
            tracking_timeout=5.0,
            cooldown_seconds=1.0,
        )

    def test_starts_disabled(self):
        self.assertFalse(self.gate.active)

    def test_peace_must_be_held_for_five_seconds(self):
        self.assertFalse(self.gate.update([pose(Gesture.PEACE)], now=0.0).active)
        self.assertFalse(self.gate.update([pose(Gesture.PEACE)], now=4.9).active)
        status = self.gate.update([pose(Gesture.PEACE)], now=5.0)
        self.assertTrue(status.active)
        self.assertEqual(status.event, "activated")

    def test_changing_pose_resets_activation_hold(self):
        self.gate.update([pose(Gesture.PEACE)], now=0.0)
        self.gate.update([pose(Gesture.POINT)], now=2.0)
        status = self.gate.update([pose(Gesture.PEACE)], now=3.0)
        self.assertFalse(status.active)
        self.gate.update([pose(Gesture.PEACE)], now=7.9)
        self.assertTrue(
            self.gate.update([pose(Gesture.PEACE)], now=8.0).active
        )

    def test_fist_deactivates_after_five_seconds_and_cooldown(self):
        self.gate.update([pose(Gesture.PEACE)], now=0.0)
        self.gate.update([pose(Gesture.PEACE)], now=5.0)
        # Transition cooldown ends at 6.0; holding starts after it.
        self.gate.update([pose(Gesture.FIST)], now=5.5)
        self.gate.update([pose(Gesture.FIST)], now=6.0)
        self.assertTrue(self.gate.active)
        status = self.gate.update([pose(Gesture.FIST)], now=11.0)
        self.assertFalse(status.active)
        self.assertEqual(status.event, "deactivated")

    def test_tracking_loss_fails_closed_after_five_seconds(self):
        self.gate.update([pose(Gesture.PEACE)], now=0.0)
        self.gate.update([pose(Gesture.PEACE)], now=5.0)
        self.assertTrue(self.gate.active)
        self.gate.update([], now=5.1)
        still_active = self.gate.update([], now=10.09)
        self.assertTrue(still_active.active)
        status = self.gate.update([], now=10.1)
        self.assertFalse(status.active)
        self.assertEqual(status.event, "tracking_lost")

    def test_left_hand_cannot_activate(self):
        status = self.gate.update([pose(Gesture.PEACE, "Left")], now=0.0)
        self.assertFalse(status.active)

    def test_unknown_or_other_gesture_does_not_activate(self):
        for gesture in (Gesture.UNKNOWN, Gesture.OPEN_PALM, Gesture.POINT):
            status = self.gate.update([pose(gesture)], now=0.0)
            self.assertFalse(status.active)

    def test_validates_timing_configuration(self):
        with self.assertRaises(ValueError):
            GestureActivation(hold_seconds=0)
        with self.assertRaises(ValueError):
            GestureActivation(tracking_timeout=0)
        with self.assertRaises(ValueError):
            GestureActivation(cooldown_seconds=-1)


if __name__ == "__main__":
    unittest.main()
