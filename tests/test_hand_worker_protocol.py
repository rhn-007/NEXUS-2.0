import unittest

from hand_control.activation import ActivationStatus
from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.protocol import HandWorkerSnapshot, snapshot_from_payload, snapshot_to_payload


class HandWorkerProtocolTests(unittest.TestCase):
    def test_motion_events_round_trip(self):
        snapshot = HandWorkerSnapshot(
            detections=(GestureDetection(Gesture.OPEN_PALM, "Left", 0.9, {}),),
            activation=ActivationStatus(False, "DISABLED", 0.0),
            fps=30.0,
            hands_detected=2,
            running=True,
            motion_events=("swipe_left",),
            two_hand_events=("zoom_in", "two_hands_open"),
        )
        restored = snapshot_from_payload(snapshot_to_payload(snapshot))
        self.assertEqual(restored.motion_events, ("swipe_left",))
        self.assertEqual(restored.two_hand_events, ("zoom_in", "two_hands_open"))

    def test_old_payload_defaults_to_no_two_hand_events(self):
        payload = {
            "detections": [],
            "activation": {"active": False, "prompt": "DISABLED", "hold_progress": 0.0},
            "fps": 0.0,
            "hands_detected": 0,
            "running": False,
        }
        restored = snapshot_from_payload(payload)
        self.assertEqual(restored.motion_events, ())
        self.assertEqual(restored.two_hand_events, ())


if __name__ == "__main__":
    unittest.main()
