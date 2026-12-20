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

    def perform_mouse_action(self, action, target=None, direction=None, amount=3):
        self.actions.append(("scroll", direction, amount))
        self.changed.set()
        return SimpleNamespace(success=True, message="scrolled")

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


class FakeTrajectoryEncoder:
    def encode(self, points):
        return "E-S" if len(points) >= 2 else ""


class FakeGestureLibrary:
    def match(self, sequence):
        if sequence == "E-S":
            return {"name": "Scroll down", "sequence": sequence, "action_id": "scroll_down"}
        return None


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
        self.assertTrue(
            any(
                action[0] == "move"
                and abs(action[1] - 0.375) < 1e-9
                and abs(action[2] - 0.625) < 1e-9
                for action in self.desktop.actions
            )
        )

    def test_cursor_position_is_smoothed_between_frames(self):
        self.controller.update(
            snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.2, 0.4))
        )
        self.assertAlmostEqual(self.controller._latest_move[0], 0.125)
        self.assertAlmostEqual(self.controller._latest_move[1], 0.375)

        self.controller.update(
            snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.8, 0.8))
        )
        x, y = self.controller._latest_move
        self.assertGreater(x, 0.125)
        self.assertLess(x, 0.875)
        self.assertGreater(y, 0.375)
        self.assertLess(y, 0.875)

    def test_cursor_calibration_maps_comfortable_region_to_all_screen_edges(self):
        from hand_control.cursor import CursorMapper

        mapper = CursorMapper(left=0.1, right=0.9, top=0.2, bottom=0.8)
        self.assertEqual(mapper.map(0.1, 0.2), (0.0, 0.0))
        self.assertEqual(mapper.map(0.9, 0.8), (1.0, 1.0))
        self.assertEqual(mapper.map(0.0, 1.0), (0.0, 1.0))

    def test_cursor_mapper_rejects_invalid_calibration(self):
        from hand_control.cursor import CursorMapper

        with self.assertRaises(ValueError):
            CursorMapper(left=0.8, right=0.2, top=0.1, bottom=0.9)

    def test_click_uses_the_same_calibrated_coordinates_as_cursor(self):
        mapper = __import__("hand_control.cursor", fromlist=["CursorMapper"]).CursorMapper(
            left=0.1, right=0.9, top=0.1, bottom=0.9
        )
        controller = HandControlController(desktop=self.desktop, cursor_mapper=mapper)
        controller.start()
        controller.update(snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.5, 0.5)))
        controller.update(snapshot(Gesture.PINCH, pointer=(0.5, 0.5)))
        self.assertTrue(self.wait_for_action("click"))
        click = next(item for item in self.desktop.actions if item[0] == "click")
        self.assertAlmostEqual(click[1], 0.5)
        self.assertAlmostEqual(click[2], 0.5)
        controller.stop(timeout=1.0)

    def test_smoothing_resets_when_cursor_gesture_ends(self):
        self.controller.update(
            snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.2, 0.4))
        )
        self.controller.update(snapshot(Gesture.POINT, pointer=(0.8, 0.8)))
        self.assertIsNone(self.controller._smoothed_position)

    def test_smoothing_alpha_must_be_between_zero_and_one(self):
        with self.assertRaises(ValueError):
            HandControlController(
                desktop=self.desktop, smoothing_alpha=0.0
            )
        with self.assertRaises(ValueError):
            HandControlController(
                desktop=self.desktop, smoothing_alpha=1.1
            )

    def test_separated_peace_does_not_move_pointer(self):
        self.controller.update(snapshot(Gesture.PEACE))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

    def test_single_index_point_does_not_move_pointer(self):
        self.controller.update(snapshot(Gesture.POINT))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

    def test_point_path_dispatches_only_a_matched_allowlisted_action(self):
        controller = HandControlController(
            desktop=self.desktop,
            trajectory_encoder=FakeTrajectoryEncoder(),
            gesture_library=FakeGestureLibrary(),
        )
        controller.start()
        controller.update(snapshot(Gesture.POINT, pointer=(0.2, 0.2)))
        controller.update(snapshot(Gesture.POINT, pointer=(0.8, 0.8)))
        controller.update(snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.5, 0.5)))
        self.assertTrue(self.wait_for_action("scroll"))
        self.assertIn(("scroll", "down", 3), self.desktop.actions)
        controller.stop(timeout=1.0)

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

    def test_pinch_survives_stabilizer_unknown_transition_and_uses_cursor_target(self):
        self.controller.update(
            snapshot(Gesture.TWO_FINGER_CURSOR, pointer=(0.2, 0.3))
        )
        self.controller.update(snapshot(Gesture.UNKNOWN, pointer=(0.8, 0.9)))
        self.controller.update(snapshot(Gesture.PINCH, pointer=(0.8, 0.9)))

        self.assertTrue(self.wait_for_action("click"))
        click = next(item for item in self.desktop.actions if item[0] == "click")
        self.assertEqual(click[0], "click")
        self.assertAlmostEqual(click[1], 0.125)
        self.assertAlmostEqual(click[2], 0.25)

    def test_first_pinch_after_activation_can_click(self):
        self.controller.update(snapshot(Gesture.PINCH, pointer=(0.35, 0.45)))
        self.assertTrue(self.wait_for_action("click"))

    def test_left_hand_two_finger_cursor_does_not_move_pointer(self):
        self.controller.update(
            snapshot(Gesture.TWO_FINGER_CURSOR, side="Left", pointer_side="Left")
        )
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

    def test_open_palm_toggles_pause_and_resume(self):
        self.controller.update(snapshot(Gesture.OPEN_PALM))
        self.assertTrue(self.controller.paused)
        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR))
        time.sleep(0.03)
        self.assertEqual(self.desktop.actions, [])

        self.controller.update(snapshot(Gesture.OPEN_PALM))
        self.assertFalse(self.controller.paused)
        self.controller.update(snapshot(Gesture.TWO_FINGER_CURSOR))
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
        isolated.update(snapshot(Gesture.TWO_FINGER_CURSOR))
        isolated.update(snapshot(Gesture.TWO_FINGER_CURSOR, active=False))
        self.assertFalse(isolated._enabled)
        self.assertIsNone(isolated._latest_move)
        self.assertTrue(isolated._queue.empty())


if __name__ == "__main__":
    unittest.main()
