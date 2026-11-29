import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from tools.desktop import DesktopControlTool


class DesktopCommandTests(unittest.TestCase):
    def setUp(self):
        self.tool = DesktopControlTool()
        foreground_patcher = patch.object(
            DesktopControlTool, "_foreground_window_handle", return_value=123
        )
        foreground_patcher.start()
        self.addCleanup(foreground_patcher.stop)

    def test_active_window_queries_are_recognized(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in (
                "what is the active window",
                "which app is active",
                "identify the active window",
            ):
                self.assertTrue(self.tool.can_handle(command), command)

    def test_typing_and_shortcuts_are_recognized(self):
        with patch("tools.desktop.sys.platform", "win32"):
            self.assertTrue(self.tool.can_handle("type Hello, world!"))
            self.assertTrue(self.tool.can_handle("select all"))
            self.assertTrue(self.tool.can_handle("save document"))

    def test_unrelated_conversation_is_not_claimed(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in (
                "tell me about robotics",
                "write a report about robotics",
                "how are you",
                "delete the old file",
            ):
                self.assertFalse(self.tool.can_handle(command), command)

    def test_non_windows_platform_is_not_claimed(self):
        with patch("tools.desktop.sys.platform", "linux"):
            self.assertFalse(self.tool.can_handle("type hello"))
            self.assertFalse(self.tool.can_handle("what app is active"))

    def test_type_text_sends_literal_braces(self):
        window = MagicMock()
        window.exists.return_value = True
        window.window_text.return_value = "Notepad"
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window

        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []
        pywinauto.Desktop = MagicMock(return_value=desktop)
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()
        pywinauto.keyboard = keyboard

        with patch.dict(sys.modules, {
            "pywinauto": pywinauto,
            "pywinauto.keyboard": keyboard,
        }), patch("tools.desktop.sys.platform", "win32"):
            result = self.tool.type_text("Hello {world}")
        self.assertTrue(result.success)
        keyboard.send_keys.assert_called_once_with(
            "Hello {{world}}", with_spaces=True, vk_packet=True
        )

    def test_document_shortcut_can_open_a_new_dialog(self):
        window = MagicMock()
        window.exists.return_value = True
        window.window_text.return_value = "Notepad"
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []
        pywinauto.Desktop = MagicMock(return_value=desktop)
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.dict(sys.modules, {
            "pywinauto": pywinauto,
            "pywinauto.keyboard": keyboard,
        }), patch("tools.desktop.sys.platform", "win32"):
            result = self.tool.send_shortcut("^o", "open document")
        self.assertTrue(result.success)
        keyboard.send_keys.assert_called_once_with("^o")

    def test_sensitive_click_requires_confirmation(self):
        window = MagicMock()
        window.exists.return_value = True
        window.window_text.return_value = "Mail"
        control = MagicMock()
        control.window_text.return_value = "Send"
        control.element_info.control_type = "Button"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.Desktop = MagicMock(return_value=desktop)

        with patch.dict(sys.modules, {"pywinauto": pywinauto}), \
             patch("tools.desktop.sys.platform", "win32"):
            result = self.tool.click_control("send")
        self.assertFalse(result.success)
        self.assertIn("confirm", result.message.lower())
        control.click_input.assert_not_called()
        self.assertEqual(self.tool._pending_confirmation, ("send", "Mail"))

    def test_confirmation_is_bound_to_original_window(self):
        self.tool._pending_confirmation = ("Send", "Mail")
        window = MagicMock()
        window.exists.return_value = True
        window.window_text.return_value = "Notepad"
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.Desktop = MagicMock(return_value=desktop)

        with patch.dict(sys.modules, {"pywinauto": pywinauto}), \
             patch("tools.desktop.sys.platform", "win32"):
            result = self.tool.confirm_pending_click()
        self.assertFalse(result.success)
        self.assertIn("window changed", result.message.lower())
        self.assertIsNone(self.tool._pending_confirmation)

    def test_ambiguous_click_is_rejected(self):
        window = MagicMock()
        window.exists.return_value = True
        window.window_text.return_value = "Editor"
        controls = []
        for _ in range(2):
            control = MagicMock()
            control.window_text.return_value = "Save"
            control.element_info.control_type = "Button"
            control.is_visible.return_value = True
            control.is_enabled.return_value = True
            controls.append(control)
        window.descendants.return_value = controls
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.Desktop = MagicMock(return_value=desktop)

        with patch.dict(sys.modules, {"pywinauto": pywinauto}), \
             patch("tools.desktop.sys.platform", "win32"):
            result = self.tool.click_control("save")
        self.assertFalse(result.success)
        self.assertIn("2 controls", result.message)
        for control in controls:
            control.click_input.assert_not_called()


if __name__ == "__main__":
    unittest.main()
