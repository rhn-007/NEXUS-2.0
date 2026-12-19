import threading
import time
import unittest
from types import SimpleNamespace

from hand_control.activation import ActivationStatus
from hand_control.controller import HandControlController
from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.worker import HandWorkerSnapshot


class FakeDesktop:
    def __init__(self):
        self.actions = []
        self.changed = threading.Event()

    def move_pointer_normalized(self, x, y):
        self.actions.append(("move", x, y))
        self.changed.set()
        return SimpleNamespace(success=True, message="pointer moved")

    def click_pointer_normalized(self, x, y):
        self.actions.append(("click", x, y))
        self.changed.set()
        return SimpleNamespace(success=True, message="clicked")

    def execute(self, query):
        self.actions.append(("execute", query))
        self.changed.set()
        return SimpleNamespace(success=True, message="confirmed")


def snapshot(gesture, *, active=True, running=True, side="Right", pointer=(0.4, 0.6), pointer_side=None):
    detections = () if gesture is None else (
        GestureDetection(gesture, side, 0.9, {}),
    )
    return HandWorkerSnapshot(
        detections=detections,
        activation=ActivationStatus(active, "active" if active else "disabled", 0.0),
        fps=30.0,
        hands_detected=len(detections),
        running=running,
        pointer_position=pointer,
        pointer_handedness=pointer_side or side,
    )


class HandControlControllerTests(unittest.TestCase):
    def setUp(self):
        self.desktop = FakeDesktop()
        self.controller = HandControlController(
            desktop=self.desktop, confirm_hold_seconds=0.5, move_hz=120
        )
        self.controller.start()
        self.addCleanup(lambda: self.controller.stop(timeout=2.0))

    def wait_for_action(self, name, count=1, timeout=1.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if sum(item[0] == name for item in self.desktop.actions) >= count:
                return True
            time.sleep(0.005)
        return False

    def test_two_finger_cursor_moves_pointer_only_when_active_and_on_right(self):
        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR, active=False))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR))
        self.assertTrue(self.wait_for_action("move"))
        self.assertIn(("move", 0.4, 0.6), self.desktop.actions)

    def test_separated_peace_does_not_move_pointer(self):
        self.controller.update(snapshot(Gesture.PEACE))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

    def test_left_hand_two_finger_cursor_does_not_move_pointer(self):
        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR, side="Left", pointer_side="Left"))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

    def test_single_index_point_does_not_move_pointer(self):
        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

    def test_pinch_clicks_once_until_released(self):
        self.controller.update(snapshot(Gesture.POINT))
        self.controller.update(snapshot(Gesture.PINCH))
        self.controller.update(snapshot(Gesture.PINCH))
        self.assertTrue(self.wait_for_action("click"))
        time.sleep(0.03)
        self.assertEqual(
            [item[0] for item in self.desktop.actions].count("click"), 1
        )

        self.controller.update(snapshot(Gesture.POINT))
        self.controller.update(snapshot(Gesture.PINCH))
        self.assertTrue(self.wait_for_action("click", count=2))
        self.assertEqual(
            [item[0] for item in self.desktop.actions].count("click"), 2
        )

    def test_left_hand_can_control_desktop_when_right_hand_is_not_used(self):
        self.controller.update(
            snapshot(Gesture.POINT, side="Left", pointer_side="Left")
        )
        self.assertTrue(self.wait_for_action("move"))
        self.assertIn(("move", 0.4, 0.6), self.desktop.actions)

    def test_open_palm_toggles_pause_and_resume(self):
        self.controller.update(snapshot(Gesture.OPEN_PALM))
        self.assertTrue(self.controller.paused)
        self.controller.update(snapshot(Gesture.POINT))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

        self.controller.update(snapshot(Gesture.OPEN_PALM))
        self.assertFalse(self.controller.paused)
        self.controller.update(snapshot(Gesture.POINT))
        self.assertTrue(self.wait_for_action("move"))

    def test_thumbs_up_requires_hold_before_confirm(self):
        self.controller.update(snapshot(Gesture.POINT, pointer=None), now=0.5)
        self.controller.update(snapshot(Gesture.THUMBS_UP), now=1.0)
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])
        self.controller.update(snapshot(Gesture.THUMBS_UP), now=1.6)
        self.assertTrue(self.wait_for_action("execute"))
        self.assertIn(("execute", "confirm"), self.desktop.actions)

    def test_activation_loss_clears_pending_actions_and_disables_controller(self):
        isolated = HandControlController(desktop=self.desktop)
        isolated.update(snapshot(Gesture.POINT))
        isolated.update(snapshot(Gesture.POINT, active=False))
        self.assertFalse(isolated._enabled)
        self.assertIsNone(isolated._latest_move)
        self.assertTrue(isolated._queue.empty())


if __name__ == "__main__":
    unittest.main()
