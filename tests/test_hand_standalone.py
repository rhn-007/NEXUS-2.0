import sys
import types
import unittest
from unittest.mock import patch

from hand_control import standalone


class StandaloneDesktopTests(unittest.TestCase):
    def test_pointer_calls_delegate_to_guarded_desktop_backend(self):
        calls = []

        class FakeDesktopControlTool:
            def move_pointer_normalized(self, x, y):
                calls.append(("move", x, y))
                return "move-result"

            def click_pointer_normalized(self, x, y):
                calls.append(("click", x, y))
                return "click-result"

            def perform_mouse_action(self, action, **kwargs):
                calls.append(("mouse", action, kwargs))
                return "mouse-result"

            def execute(self, query):
                calls.append(("execute", query))
                return "must-not-be-used"

        fake_module = types.ModuleType("tools.desktop")
        fake_module.DesktopControlTool = FakeDesktopControlTool
        with patch.dict(sys.modules, {"tools.desktop": fake_module}):
            desktop = standalone._StandaloneDesktop()

        self.assertEqual(desktop.move_pointer_normalized(0.2, 0.3), "move-result")
        self.assertEqual(desktop.click_pointer_normalized(0.4, 0.5), "click-result")
        self.assertEqual(
            desktop.perform_mouse_action("scroll", direction="down", amount=3),
            "mouse-result",
        )
        self.assertFalse(desktop.execute("confirm").success)
        self.assertEqual(
            calls,
            [
                ("move", 0.2, 0.3),
                ("click", 0.4, 0.5),
                ("mouse", "scroll", {"target": None, "direction": "down", "amount": 3}),
            ],
        )

    def test_standalone_runner_exits_cleanly_when_service_is_already_stopped(self):
        class FakeController:
            def __init__(self, desktop):
                self.desktop = desktop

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
            patch.object(standalone, "_StandaloneDesktop", lambda: object()),
            patch.object(standalone, "HandControlController", FakeController),
            patch.object(standalone, "HandControlService", FakeService),
        ):
            self.assertEqual(standalone.main([]), 0)


if __name__ == "__main__":
    unittest.main()
