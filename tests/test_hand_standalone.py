import types
import unittest
from unittest.mock import patch

from hand_control import standalone
from hand_control.activation import ActivationStatus
from hand_control.gesture_recognizer import Gesture, GestureDetection
from hand_control.protocol import HandWorkerSnapshot


def make_snapshot(gesture, x, y):
    return HandWorkerSnapshot(
        detections=(GestureDetection(Gesture(gesture), "Right", 0.9, {}),),
        activation=ActivationStatus(True, "active", 0.0),
        fps=30.0,
        hands_detected=1,
        running=True,
        hand_positions=(("Right", x, y, 0.0),),
    )


class StandaloneSpatialTests(unittest.TestCase):
    def test_spatial_controller_manipulates_virtual_panel_without_desktop_input(self):
        controller = standalone._SpatialOnlyController()
        controller.start()
        controller.update(make_snapshot("pinch", 0.32, 0.46))
        self.assertEqual(controller.last_state["held_by"], {"Right": "panel-1"})
        controller.update(make_snapshot("pinch", 0.55, 0.62))
        panel = next(
            item for item in controller.last_state["panels"]
            if item["id"] == "panel-1"
        )
        self.assertGreater(panel["x"], 0.32)
        self.assertGreater(panel["y"], 0.46)
        self.assertFalse(hasattr(controller, "move_pointer_normalized"))
        self.assertFalse(hasattr(controller, "click_pointer_normalized"))

    def test_releasing_pinch_leaves_panel_at_its_last_position(self):
        controller = standalone._SpatialOnlyController()
        controller.start()
        controller.update(make_snapshot("pinch", 0.32, 0.46))
        controller.update(make_snapshot("pinch", 0.50, 0.60))
        before = controller.last_state["panels"][0]
        controller.update(make_snapshot("open_palm", 0.50, 0.60))
        after = controller.last_state["panels"][0]
        self.assertEqual(controller.last_state["held_by"], {})
        self.assertEqual((after["x"], after["y"]), (before["x"], before["y"]))

    def test_standalone_runner_exits_cleanly_when_service_is_already_stopped(self):
        class FakeService:
            def __init__(self, controller, debug_preview=False):
                self.controller = controller
                self.debug_preview = debug_preview
                self.last_error = None
                self.snapshot = types.SimpleNamespace(
                    activation=types.SimpleNamespace(prompt="HAND CONTROL DISABLED"),
                    error=None,
                    running=False,
                )

            @property
            def is_running(self):
                return False

            def start(self):
                return None

            def stop(self, timeout=5.0):
                return True

        with (
            patch.object(standalone.os, "name", "nt"),
            patch.object(standalone, "HandControlService", FakeService),
        ):
            self.assertEqual(standalone.main([]), 0)


if __name__ == "__main__":
    unittest.main()
