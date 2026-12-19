import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tools.desktop import DesktopControlTool


class DesktopPointerTests(unittest.TestCase):
    def setUp(self):
        self.tool = DesktopControlTool()

    def test_normalized_pointer_maps_to_screen_pixels(self):
        with patch.object(DesktopControlTool, "_screen_dimensions", return_value=(1920, 1080)):
            self.assertEqual(
                self.tool._normalized_screen_point(1.0, 0.5),
                (0, 540),
            )
            self.assertEqual(
                self.tool._normalized_screen_point(0.0, 0.5),
                (1919, 540),
            )

    def test_normalized_pointer_rejects_invalid_coordinates(self):
        for point in ((-0.1, 0.5), (0.5, 1.1), (float("nan"), 0.2), ("bad", 0.2)):
            with self.subTest(point=point):
                self.assertIsNone(self.tool._normalized_screen_point(*point))

    def test_move_pointer_dispatches_normalized_position(self):
        mouse = types.ModuleType("pywinauto.mouse")
        mouse.move = MagicMock()
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []
        pywinauto.mouse = mouse

        with patch("tools.desktop.sys.platform", "win32"), \
             patch.object(DesktopControlTool, "_screen_dimensions", return_value=(100, 100)), \
             patch.dict(sys.modules, {"pywinauto": pywinauto, "pywinauto.mouse": mouse}):
            result = self.tool.move_pointer_normalized(0.5, 0.5)

        self.assertTrue(result.success)
        mouse.move.assert_called_once_with(coords=(50, 50))


    def test_pointer_click_dispatches_only_after_accessible_target_check(self):
        window = MagicMock()
        window.rectangle.return_value = SimpleNamespace(
            left=0, top=0, right=99, bottom=99
        )
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.window_text.return_value = "Open"
        control.element_info.control_type = "Button"
        desktop = MagicMock()
        desktop.from_point.return_value = control
        mouse = types.ModuleType("pywinauto.mouse")
        mouse.click = MagicMock()
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []
        pywinauto.mouse = mouse

        with patch("tools.desktop.sys.platform", "win32"), \
             patch.object(DesktopControlTool, "_screen_dimensions", return_value=(100, 100)), \
             patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Editor"), \
             patch.object(self.tool, "_desktop", return_value=desktop), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.dict(sys.modules, {"pywinauto": pywinauto, "pywinauto.mouse": mouse}):
            result = self.tool.click_pointer_normalized(0.5, 0.5)

        self.assertTrue(result.success)
        mouse.click.assert_called_once_with(button="left", coords=(50, 50))

    def test_pointer_click_refuses_sensitive_control(self):
        window = MagicMock()
        window.rectangle.return_value = SimpleNamespace(
            left=0, top=0, right=99, bottom=99
        )
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.window_text.return_value = "Delete"
        control.element_info.control_type = "Button"
        desktop = MagicMock()
        desktop.from_point.return_value = control

        with patch("tools.desktop.sys.platform", "win32"), \
             patch.object(DesktopControlTool, "_screen_dimensions", return_value=(100, 100)), \
             patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Editor"), \
             patch.object(self.tool, "_desktop", return_value=desktop):
            result = self.tool.click_pointer_normalized(0.5, 0.5)

        self.assertFalse(result.success)
        self.assertIn("sensitive action", result.message)
