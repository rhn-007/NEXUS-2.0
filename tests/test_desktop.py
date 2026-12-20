import os
import sys
import threading
import tempfile
import types
import unittest
from unittest.mock import MagicMock, call, patch

from tools.desktop import DesktopControlTool
from tools.response import ToolResponse


class DesktopCommandTests(unittest.TestCase):
    def setUp(self):
        self.tool = DesktopControlTool()
        foreground_patcher = patch.object(
            DesktopControlTool, "_foreground_window_handle", return_value=123
        )
        foreground_patcher.start()
        self.addCleanup(foreground_patcher.stop)
        details_patcher = patch.object(
            DesktopControlTool, "_native_foreground_details",
            return_value=("", None)
        )
        details_patcher.start()
        self.addCleanup(details_patcher.stop)

    def test_active_window_queries_are_recognized(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in (
                "what is the active window",
                "which app is active",
                "identify the active window",
            ):
                self.assertTrue(self.tool.can_handle(command), command)

    def test_active_foreground_window_phrasing_is_recognized(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in (
                "what is the active foreground window",
                "which foreground window is active",
                "what is the active application",
            ):
                self.assertTrue(self.tool.can_handle(command), command)

    def test_terminal_host_with_nexus_console_title_is_ignored(self):
        import ctypes

        kernel32 = MagicMock()
        kernel32.GetConsoleWindow.return_value = 0

        def get_console_title(buffer, _size):
            buffer.value = "NEXUS Launcher"
            return len(buffer.value)

        kernel32.GetConsoleTitleW.side_effect = get_console_title
        fake_windll = MagicMock()
        fake_windll.kernel32 = kernel32

        with patch.object(ctypes, "windll", fake_windll, create=True):
            with patch.object(
                DesktopControlTool,
                "_native_foreground_details",
                return_value=("NEXUS Launcher", 1668),
            ):
                self.assertTrue(
                    DesktopControlTool._is_nexus_window(456, 1668)
                )

    def test_transient_task_switching_window_is_rejected(self):
        self.assertTrue(self.tool._is_transient_window("Task Switching"))
        self.assertTrue(self.tool._is_transient_window("  Task View  "))
        self.assertFalse(self.tool._is_transient_window("Untitled - Notepad"))

    def test_typing_and_shortcuts_are_recognized(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in (
                "type Hello, world!",
                "Insert the text — this was added by NEXUS.",
                "Insert this text: Hello NEXUS",
                "Enter the following text: Testing 123",
                "Insert text: Preserve Case!",
            ):
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))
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


    def test_active_window_uses_native_title_and_process_id(self):
        window = MagicMock()
        window.is_visible.return_value = True
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.Desktop = MagicMock(return_value=desktop)

        with patch.dict(sys.modules, {"pywinauto": pywinauto}), \
             patch("tools.desktop.sys.platform", "win32"), \
             patch.object(
                 self.tool, "_native_foreground_details",
                 return_value=("Untitled - Notepad", 26312)
             ):
            result = self.tool.describe_active_window()

        self.assertTrue(result.success)
        self.assertIn("Untitled - Notepad", result.message)
        self.assertIn("26312", result.message)
        self.assertEqual(result.data["window_title"], "Untitled - Notepad")
        self.assertEqual(result.data["process_id"], 26312)

    def test_current_foreground_query_reports_nexus_window(self):
        with patch("tools.desktop.sys.platform", "win32"), \
             patch.object(self.tool, "_foreground_window_handle", return_value=321), \
             patch.object(
                 self.tool, "_native_foreground_details",
                 return_value=("NEXUS Launcher", os.getpid())
             ):
            result = self.tool.describe_foreground_window()

        self.assertTrue(result.success)
        self.assertIn("NEXUS Launcher", result.message)
        self.assertEqual(result.data["process_id"], os.getpid())

    def test_nexus_foreground_uses_last_external_application(self):
        window = MagicMock()
        window.is_visible.return_value = True
        desktop = MagicMock()
        desktop.window.return_value.wrapper_object.return_value = window
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.Desktop = MagicMock(return_value=desktop)
        self.tool._last_external_window = {
            "handle": 456,
            "title": "Untitled - Notepad",
            "process_id": 9876,
        }

        with patch.dict(sys.modules, {"pywinauto": pywinauto}), \
             patch("tools.desktop.sys.platform", "win32"), \
             patch.object(self.tool, "_foreground_window_handle", return_value=123), \
             patch.object(
                 self.tool, "_native_foreground_details",
                 return_value=("NEXUS Launcher", os.getpid())
             ):
            result = self.tool.describe_active_window()

        self.assertTrue(result.success)
        self.assertIn("Untitled - Notepad", result.message)
        desktop.window.assert_called_once_with(handle=456)

    def test_desktop_execute_initializes_and_uninitializes_sta_com(self):
        import ctypes

        ole32 = MagicMock()
        ole32.CoInitializeEx.return_value = 0
        fake_windll = MagicMock()
        fake_windll.ole32 = ole32
        observed = []

        def action(_query):
            observed.append(threading.current_thread().name)
            return "sta-result"

        with patch("tools.desktop.sys.platform", "win32"), \
             patch.object(ctypes, "windll", fake_windll, create=True), \
             patch.object(self.tool, "_execute_action", side_effect=action):
            result = self.tool.execute("test")

        self.assertEqual(result, "sta-result")
        self.assertEqual(observed, ["NEXUS-Desktop-STA"])
        ole32.CoInitializeEx.assert_called_once_with(None, 0x2)
        ole32.CoUninitialize.assert_called_once()

    def test_focus_target_window_verifies_foreground_activation(self):
        window = MagicMock()
        window.is_minimized.return_value = False
        self.tool._last_window_info = {"handle": 456, "title": "Notepad"}
        with patch.object(
            self.tool, "_foreground_window_handle", side_effect=[999, 456]
        ), patch("tools.desktop.time.sleep"):
            focused, error = self.tool._focus_target_window(window, "Notepad")
        self.assertTrue(focused)
        self.assertIsNone(error)
        window.set_focus.assert_called_once()

    def test_focus_target_window_rejects_wrong_foreground_window(self):
        window = MagicMock()
        window.is_minimized.return_value = False
        self.tool._last_window_info = {"handle": 456, "title": "Notepad"}
        with patch.object(
            self.tool, "_foreground_window_handle", return_value=999
        ), patch.object(
            self.tool, "_native_foreground_details",
            return_value=("NEXUS Launcher", 1234)
        ), patch("tools.desktop.time.monotonic", side_effect=[0, 2]), patch(
            "tools.desktop.time.sleep"
        ):
            focused, error = self.tool._focus_target_window(window, "Notepad")
        self.assertFalse(focused)
        self.assertIn("did not send any keystrokes", error)

    def test_type_text_uses_unicode_clipboard_paste(self):
        window = MagicMock()
        window.is_visible.return_value = True
        window.is_minimized.return_value = False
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
        }), patch("tools.desktop.sys.platform", "win32"), patch.object(
            self.tool, "_paste_text_via_clipboard", return_value="previous clipboard"
        ) as paste, patch.object(
            self.tool, "_set_clipboard_text"
        ) as restore, patch("tools.desktop.time.sleep"):
            result = self.tool.type_text("Hello {world}")

        self.assertTrue(result.success)
        paste.assert_called_once_with("Hello {world}")
        keyboard.send_keys.assert_called_once_with("^v")
        restore.assert_called_once_with("previous clipboard")

    def test_specific_text_selection_commands_are_routed_to_desktop(self):
        commands = (
            "Select the word brown",
            "Select word brown",
            "Highlight the word brown",
            "Select the phrase hello world",
            'Select the text "hello world"',
            "Please highlight this string: NEXUS Ready",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_selection_target_extraction_preserves_case_and_quotes(self):
        cases = {
            "Select the word brown": "brown",
            "Select word Brown": "Brown",
            "Highlight the phrase Hello World": "Hello World",
            'Select the text "hello, World!"': "hello, World!",
            "Please highlight this string: NEXUS Ready.": "NEXUS Ready",
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(self.tool._selection_target(command), expected)

    def test_ordinal_paragraph_selection_commands_are_routed_to_desktop(self):
        commands = (
            "Select the first paragraph",
            "Highlight the second paragraph",
            "Select paragraph 2",
            "Please select the last paragraph.",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_paragraph_selection_index_parses_ordinals_and_numbers(self):
        cases = {
            "Select the first paragraph": 0,
            "Highlight the second paragraph": 1,
            "Select paragraph 3": 2,
            "Select the last paragraph": -1,
            "Please select the fifth paragraph.": 4,
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(
                    self.tool._paragraph_selection_index(command), expected
                )

    def test_paragraph_selection_uses_blank_lines_and_verified_selector(self):
        window = MagicMock()
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.element_info.control_type = "Edit"
        document_text = (
            "First line.\r\nSecond line.\r\nThird line."
            "\r\n\r\nSecond paragraph."
        )
        control.iface_text.DocumentRange.GetText.return_value = document_text
        window.descendants.return_value = [control]
        response = ToolResponse.success("selected", {})

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_select_offsets", return_value=response) as select:
            result = self.tool.select_paragraph(0)

        self.assertTrue(result.success)
        self.assertEqual(result.data["paragraph_index"], 1)
        self.assertEqual(result.data["paragraph_count"], 2)
        args = select.call_args.args
        self.assertEqual(args[4:7], (0, len("First line.\r\nSecond line.\r\nThird line."),
                                     "First line.\r\nSecond line.\r\nThird line."))

    def test_paragraph_selection_rejects_out_of_range_index(self):
        window = MagicMock()
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.element_info.control_type = "Edit"
        control.iface_text.DocumentRange.GetText.return_value = "Only paragraph."
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.select_paragraph(1)

        self.assertFalse(result.success)
        self.assertIn("couldn't find the requested paragraph", result.message.lower())

    def test_line_selection_index_parses_ordinals_and_numbers(self):
        cases = {
            "Select the first line": 0,
            "Highlight the second line": 1,
            "Select line 3": 2,
            "Select the last line": -1,
            "Please highlight line 10.": 9,
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(self.tool._line_selection_index(command), expected)

    def test_line_selection_commands_are_routed_to_desktop(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in ("Select the first line", "Highlight line 4"):
                self.assertTrue(self.tool.can_handle(command), command)

    def test_keyboard_document_and_window_commands_are_routed(self):
        commands = (
            "Press the key Enter",
            "Move the cursor to the end of the document",
            "Switch to the Notepad window",
            "Open the document C:\\docs\\report.txt",
            "Save the document as C:\\docs\\copy.txt",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command), command)

    def test_direct_document_paths_are_routed(self):
        with patch("tools.desktop.sys.platform", "win32"):
            self.assertTrue(self.tool.can_handle("Open C:\\docs\\report.txt"))
            self.assertTrue(self.tool.can_handle("Save as C:\\docs\\copy.txt"))

    def test_execute_routes_line_selection_to_line_selector(self):
        with patch.object(self.tool, "select_line", return_value="line-result") as select:
            result = self.tool._execute_action("Select the second line")
        self.assertEqual(result, "line-result")
        select.assert_called_once_with(1)

    def test_execute_routes_window_switching_to_verified_switcher(self):
        with patch.object(self.tool, "switch_to_window", return_value="switch-result") as switch:
            result = self.tool._execute_action("Switch to the Notepad window")
        self.assertEqual(result, "switch-result")
        switch.assert_called_once_with("Notepad")

    def test_text_insertion_payload_supports_multiword_lead_ins(self):
        cases = (
            ("Enter the following text: Testing 123", "Testing 123"),
            ("Insert the text — this was added by NEXUS.", "this was added by NEXUS."),
            ("Insert this text: Keep ALL Case!", "Keep ALL Case!"),
            ("Enter following text: Another test", "Another test"),
            ("Insert a new line and type NEXUS insertion test", "\r\nNEXUS insertion test"),
            ("Start a new line and write Hello there", "\r\nHello there"),
            ("Add NEXUS status on the next line", "\r\nNEXUS status"),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.tool._text_insertion_payload(command), expected)

    def test_composite_line_insertion_is_routed_to_desktop(self):
        commands = (
            "Insert a new line and type NEXUS insertion test",
            "Start a new line and write Hello there",
            "Add NEXUS status on the next line",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_insert_text_preserves_original_case(self):
        cases = (
            ("Insert text Hello NEXUS!", "Hello NEXUS!"),
            ("Insert the text — this was added by NEXUS.", "this was added by NEXUS."),
            ("Insert this text: Keep ALL Case!", "Keep ALL Case!"),
            ("Enter the following text: Line one\nLine two", "Line one\nLine two"),
            ("Type Hello, world!", "Hello, world!"),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                with patch.object(self.tool, "type_text", return_value="typed") as type_text:
                    result = self.tool._execute_action(command)
                self.assertEqual(result, "typed")
                type_text.assert_called_once_with(expected)

    def test_composite_line_insertion_executes_as_newline_plus_payload(self):
        with patch.object(self.tool, "type_text", return_value="typed") as type_text:
            result = self.tool._execute_action(
                "Insert a new line and type NEXUS insertion test"
            )
        self.assertEqual(result, "typed")
        type_text.assert_called_once_with("\r\nNEXUS insertion test")

    def test_exact_quoted_replacement_is_routed_and_preserves_values(self):
        command = 'Replace the phrase "Brown Fox" with NEXUS!'
        with patch("tools.desktop.sys.platform", "win32"):
            self.assertTrue(self.tool.can_handle(command))
        with patch.object(self.tool, "replace_text", return_value="replaced") as replace:
            result = self.tool._execute_action(command)
        self.assertEqual(result, "replaced")
        replace.assert_called_once_with("Brown Fox", "NEXUS!")

    def test_exact_replacement_refuses_ambiguous_multiple_matches(self):
        selected = ToolResponse.success(
            "selected", {"occurrence_count": 2, "occurrence_index": 1}
        )
        with patch.object(self.tool, "select_text", return_value=selected), \
             patch.object(self.tool, "type_text") as type_text:
            result = self.tool.replace_text("same phrase", "replacement")
        self.assertFalse(result.success)
        self.assertIn("appears 2 times", result.message)
        type_text.assert_not_called()

    def test_delete_selected_text_uses_delete_key(self):
        self.assertEqual(self.tool._shortcut_for("delete selected text"), "{DELETE}")
        with patch("tools.desktop.sys.platform", "win32"):
            self.assertTrue(self.tool.can_handle("delete selected text"))

    def test_replacement_preserves_trailing_punctuation(self):
        with patch.object(self.tool, "type_text", return_value="replaced") as type_text:
            result = self.tool._execute_action(
                "Replace the selected text with Hello NEXUS!"
            )
        self.assertEqual(result, "replaced")
        type_text.assert_called_once_with("Hello NEXUS!")

    def test_save_as_refuses_to_overwrite_existing_file(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "existing.txt"
            destination.write_text("keep this content", encoding="utf-8")
            with patch.object(self.tool, "send_shortcut") as shortcut:
                result = self.tool.save_document_as(str(destination))
        self.assertFalse(result.success)
        self.assertIn("won't overwrite", result.message)
        shortcut.assert_not_called()

    def test_press_key_rejects_unlisted_keys(self):
        result = self.tool.press_key("format disk")
        self.assertFalse(result.success)
        self.assertIn("supported safe-key list", result.message)

    def test_selection_target_does_not_claim_select_all(self):
        self.assertIsNone(self.tool._selection_target("Select all text"))

    def test_selection_target_does_not_claim_general_selection_prompts(self):
        self.assertIsNone(self.tool._selection_target("Select a topic for me"))
        self.assertIsNone(self.tool._selection_target("Highlight an interesting idea"))

    def test_quoted_selection_target_needs_no_descriptor(self):
        self.assertEqual(
            self.tool._selection_target('Select "hello world"'),
            "hello world",
        )

    def test_specific_text_selection_uses_verified_range(self):
        window = MagicMock()
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.element_info.control_type = "Edit"
        document_range = control.iface_text.DocumentRange
        document_range.GetText.return_value = "The quick brown fox."
        window.descendants.return_value = [control]
        response = ToolResponse.success("selected", {})

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_select_offsets", return_value=response) as select:
            result = self.tool.select_text("brown")

        self.assertTrue(result.success)
        self.assertEqual(result.data["occurrence_count"], 1)
        self.assertEqual(select.call_args.args[4:7], (10, 15, "brown"))

    def test_selection_verification_rejects_provider_selecting_whole_document(self):
        control = MagicMock()
        control.handle = 123
        control.class_name.return_value = "CustomText"
        text_pattern = MagicMock()
        document_range = MagicMock()
        selected_range = MagicMock()
        selected_range.GetText.return_value = "brown"
        document_range.Clone.return_value = selected_range
        actual_range = MagicMock()
        actual_range.GetText.return_value = "The quick brown fox."
        text_pattern.GetSelection.return_value = [actual_range]

        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []
        with patch.dict(sys.modules, {
            "pywinauto": pywinauto,
            "pywinauto.keyboard": keyboard,
        }):
            result = self.tool._select_offsets(
                control, text_pattern, document_range,
                "The quick brown fox.", 10, 15, "brown", "Notepad",
            )

        self.assertFalse(result.success)
        self.assertIn("did not preserve the exact selection", result.message.lower())
        keyboard.send_keys.assert_called_once_with("{RIGHT}")

    def test_selection_verification_accepts_only_exact_provider_selection(self):
        control = MagicMock()
        control.handle = 123
        control.class_name.return_value = "CustomText"
        text_pattern = MagicMock()
        document_range = MagicMock()
        selected_range = MagicMock()
        selected_range.GetText.return_value = "brown"
        document_range.Clone.return_value = selected_range
        actual_range = MagicMock()
        actual_range.GetText.return_value = "brown"
        text_pattern.GetSelection.return_value = [actual_range]

        result = self.tool._select_offsets(
            control, text_pattern, document_range,
            "The quick brown fox.", 10, 15, "brown", "Notepad",
        )

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])

    def test_selection_verification_reads_com_text_range_arrays(self):
        control = MagicMock()
        control.handle = 123
        control.class_name.return_value = "CustomText"
        text_pattern = MagicMock()
        document_range = MagicMock()
        selected_range = MagicMock()
        selected_range.GetText.return_value = "brown"
        document_range.Clone.return_value = selected_range

        com_ranges = MagicMock()
        com_ranges.Length = 1
        actual_range = MagicMock()
        actual_range.GetText.return_value = "brown"
        com_ranges.GetElement.return_value = actual_range
        text_pattern.GetSelection.return_value = com_ranges

        result = self.tool._select_offsets(
            control, text_pattern, document_range,
            "The quick brown fox.", 10, 15, "brown", "Notepad",
        )

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])
        com_ranges.GetElement.assert_called_once_with(0)

    def test_specific_text_selection_reports_missing_text(self):
        window = MagicMock()
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.element_info.control_type = "Edit"
        control.iface_text.DocumentRange.GetText.return_value = "The quick fox."
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), patch.object(self.tool, "_window_title", return_value="Notepad"), patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.select_text("brown")

        self.assertFalse(result.success)
        self.assertIn("couldn't find the exact text", result.message.lower())

    def test_specific_text_selection_reports_unsupported_text_pattern(self):
        window = MagicMock()
        control = MagicMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.element_info.control_type = "Edit"
        del control.iface_text
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), patch.object(self.tool, "_window_title", return_value="Notepad"), patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.select_text("brown")

        self.assertFalse(result.success)
        self.assertIn("couldn't find an editable text control", result.message.lower())

    def test_specific_selection_command_executes_selection_not_search(self):
        with patch.object(self.tool, "select_text", return_value="selection-result") as select_text:
            result = self.tool._execute_action("Select the word Brown")

        self.assertEqual(result, "selection-result")
        select_text.assert_called_once_with("Brown")

    def test_natural_editing_phrases_resolve_to_shortcuts(self):
        cases = {
            "Save the document": "^s",
            "Save this document": "^s",
            "Save the current document": "^s",
            "Save my current document": "^s",
            "Save the open document": "^s",
            "Save the current file": "^s",
            "Please save my current document": "^s",
            "Save the file": "^s",
            "Save my work": "^s",
            "Save changes": "^s",
            "Please save the document": "^s",
            "Save as": "^+s",
            "Save the document as": "^+s",
            "Save this file as": "^+s",
            "Save as a copy": "^+s",
            "Select all text.": "^a",
            "Select all of the text": "^a",
            "Highlight all text": "^a",
            "Copy the selected text": "^c",
            "Copy selected text": "^c",
            "Copy all text": "^a^c",
            "Copy all of the text": "^a^c",
            "Copy everything": "^a^c",
            "Copy text": "^c",
            "Cut all text": "^a^x",
            "Cut all of the text": "^a^x",
            "Cut everything": "^a^x",
            "Cut selected text": "^x",
            "Paste the text": "^v",
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(self.tool._shortcut_for(command), expected)
                with patch("tools.desktop.sys.platform", "win32"):
                    self.assertTrue(self.tool.can_handle(command))

    def test_current_line_deletion_commands_are_routed_to_desktop(self):
        commands = (
            "Delete the current line",
            "Please remove current line.",
            "Delete the line at the cursor",
            "Remove the line under the cursor",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_current_line_deletion_verifies_selection_before_deleting(self):
        window = MagicMock()
        control = MagicMock()
        text_pattern = MagicMock()
        candidate = (0, control, text_pattern, MagicMock(), "first\nsecond\nthird")
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_text_control", return_value=(candidate, candidate[4], None)), \
             patch.object(self.tool, "_selected_texts", return_value=["second"]), \
             patch.dict(sys.modules, {"pywinauto.keyboard": keyboard}), \
             patch("tools.desktop.time.sleep"):
            result = self.tool._execute_action("Delete the current line")

        self.assertTrue(result.success)
        self.assertEqual(result.data["deleted_text"], "second")
        self.assertEqual(
            [call.args[0] for call in keyboard.send_keys.call_args_list],
            ["{HOME}", "+{END}", "{DELETE}", "{DELETE}"],
        )

    def test_current_line_deletion_does_not_delete_unverified_selection(self):
        window = MagicMock()
        control = MagicMock()
        text_pattern = MagicMock()
        candidate = (0, control, text_pattern, MagicMock(), "first\nsecond")
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_text_control", return_value=(candidate, candidate[4], None)), \
             patch.object(self.tool, "_selected_texts", return_value=["second\nthird"]), \
             patch.dict(sys.modules, {"pywinauto.keyboard": keyboard}), \
             patch("tools.desktop.time.sleep"):
            result = self.tool._execute_action("Delete the current line")

        self.assertFalse(result.success)
        self.assertEqual(
            [call.args[0] for call in keyboard.send_keys.call_args_list],
            ["{HOME}", "+{END}", "{RIGHT}"],
        )

    def test_current_word_deletion_commands_are_routed_to_desktop(self):
        commands = (
            "Delete the current word",
            "Please remove current word.",
            "Delete the word under the cursor",
            "Remove the word at the cursor",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_current_word_deletion_selects_and_verifies_before_deleting(self):
        window = MagicMock()
        control = MagicMock()
        text_pattern = MagicMock()
        candidate = (0, control, text_pattern, MagicMock(), "alpha testing omega")
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_text_control", return_value=(candidate, "alpha testing omega", None)), \
             patch.object(self.tool, "_selected_texts", return_value=["testing "]), \
             patch.dict(sys.modules, {"pywinauto.keyboard": keyboard}), \
             patch("tools.desktop.time.sleep"):
            result = self.tool._execute_action("Delete the current word")

        self.assertTrue(result.success)
        self.assertEqual(result.data["deleted_text"], "testing")
        self.assertEqual(
            [call.args[0] for call in keyboard.send_keys.call_args_list],
            ["^{LEFT}", "^+{RIGHT}", "{DELETE}"],
        )

    def test_current_word_deletion_does_not_delete_unverified_selection(self):
        window = MagicMock()
        control = MagicMock()
        text_pattern = MagicMock()
        candidate = (0, control, text_pattern, MagicMock(), "alpha beta")
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_text_control", return_value=(candidate, "alpha beta", None)), \
             patch.object(self.tool, "_selected_texts", return_value=["beta gamma"]), \
             patch.dict(sys.modules, {"pywinauto.keyboard": keyboard}), \
             patch("tools.desktop.time.sleep"):
            result = self.tool._execute_action("Delete the current word")

        self.assertFalse(result.success)
        self.assertEqual(
            [call.args[0] for call in keyboard.send_keys.call_args_list],
            ["^{LEFT}", "^+{RIGHT}", "{RIGHT}"],
        )

    def test_named_text_deletion_commands_are_routed_to_desktop(self):
        commands = (
            "Delete the word testing",
            "Please delete word testing.",
            "Remove the word 'testing'",
            "Delete the phrase quick brown fox",
            "Remove this text: obsolete heading",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_named_text_deletion_selects_exact_target_before_deleting(self):
        selection = ToolResponse.success("Selected exact text.")
        deletion = ToolResponse.success("Deleted selected text.")
        with patch.object(self.tool, "select_text", return_value=selection) as select, \
             patch.object(self.tool, "send_shortcut", return_value=deletion) as delete:
            result = self.tool._execute_action("Delete the word testing")

        self.assertIs(result, deletion)
        select.assert_called_once_with("testing")
        delete.assert_called_once_with("{DELETE}", "delete testing")

    def test_named_text_deletion_stops_when_exact_selection_fails(self):
        failure = ToolResponse.failure("I couldn't find the exact text.")
        with patch.object(self.tool, "select_text", return_value=failure) as select, \
             patch.object(self.tool, "send_shortcut") as delete:
            result = self.tool._execute_action("Delete the word missing")

        self.assertIs(result, failure)
        select.assert_called_once_with("missing")
        delete.assert_not_called()

    def test_natural_replacement_commands_are_routed_to_desktop(self):
        commands = (
            "replace the selected text with hello from NEXUS",
            "replace selected text with Updated heading",
            "replace the highlighted content with New content",
            "please replace the selected text with Final version",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))

    def test_replacement_preserves_payload_casing(self):
        with patch.object(
            self.tool, "type_text", return_value="replacement-result"
        ) as type_text:
            result = self.tool._execute_action(
                "replace the selected text with hello from NEXUS"
            )

        self.assertEqual(result, "replacement-result")
        type_text.assert_called_once_with("hello from NEXUS")

    def test_save_document_phrasing_is_routed_to_desktop(self):
        with patch("tools.desktop.sys.platform", "win32"):
            for command in (
                "Save the document",
                "Save this document",
                "Save the file",
                "Save my work",
                "Please save the document",
            ):
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))
                    self.assertEqual(self.tool._shortcut_for(command), "^s")

    def test_word_save_as_uses_f12_instead_of_apply_styles(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        window = MagicMock()
        success = ToolResponse.success("Shortcut sent.")
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "NEXUS Save As Test.docx"
            with (
                patch.object(self.tool, "_active_window", return_value=(window, None)),
                patch.object(self.tool, "_window_title", return_value="Document1 - Word"),
                patch.object(self.tool, "send_shortcut", return_value=success) as send,
                patch.object(self.tool, "_wait_for_file_dialog", return_value=None),
            ):
                result = self.tool.save_document_as(str(destination))

        send.assert_called_once_with("{F12}", "save as")

    def test_non_word_save_as_keeps_ctrl_shift_s(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        window = MagicMock()
        success = ToolResponse.success("Shortcut sent.")
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "NEXUS Save As Test.txt"
            with (
                patch.object(self.tool, "_active_window", return_value=(window, None)),
                patch.object(self.tool, "_window_title", return_value="Untitled - Notepad"),
                patch.object(self.tool, "send_shortcut", return_value=success) as send,
                patch.object(self.tool, "_wait_for_file_dialog", return_value=None),
            ):
                result = self.tool.save_document_as(str(destination))

        send.assert_called_once_with("^+s", "save as")

    def test_plain_save_as_uses_word_specific_shortcut(self):
        window = MagicMock()
        result = ToolResponse.success("Shortcut sent.")
        with (
            patch.object(self.tool, "_active_window", return_value=(window, None)),
            patch.object(self.tool, "_window_title", return_value="Document1 - Word"),
            patch.object(self.tool, "send_shortcut", return_value=result) as send,
        ):
            actual = self.tool._execute_action("Save As")

        self.assertIs(actual, result)
        send.assert_called_once_with("{F12}", "save as")

    def test_paste_copied_or_clipboard_text_commands_are_routed_to_desktop(self):
        commands = (
            "Paste the copied text",
            "Paste copied text",
            "Paste the clipboard contents",
            "Paste my copied content",
            "Paste what I copied",
            "Paste from the clipboard",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))
                    self.assertEqual(self.tool._shortcut_for(command), "^v")

    def test_paste_copied_text_sends_paste_shortcut(self):
        result = ToolResponse.success("Paste shortcut sent.")
        with patch.object(self.tool, "send_shortcut", return_value=result) as send:
            actual = self.tool._execute_action("Paste the copied text")

        self.assertIs(actual, result)
        send.assert_called_once_with("^v", "paste the copied text")

    def test_new_document_commands_are_routed_to_desktop_workflow(self):
        commands = (
            "Create a new blank document",
            "Create a blank document",
            "Make a new document",
            "Start a blank document",
            "Open a new document",
            "New document",
            "New blank document",
            "Please create a new document.",
        )
        with patch("tools.desktop.sys.platform", "win32"):
            for command in commands:
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))
                    self.assertIsNone(self.tool._shortcut_for(command))

    def test_new_document_command_uses_context_aware_workflow(self):
        result = ToolResponse.success("New document workflow started.")
        with patch.object(self.tool, "create_new_document", return_value=result) as create:
            actual = self.tool._execute_action("Create a new blank document")

        self.assertIs(actual, result)
        create.assert_called_once_with()

    def test_cut_all_selects_document_and_verifies_clipboard(self):
        window = MagicMock()
        self.tool._last_window_info = {"handle": 123, "title": "Notepad"}
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_clipboard_sequence_number", return_value=10), \
             patch.object(self.tool, "_verify_copy_to_clipboard", return_value="sample text") as verify, \
             patch.dict(sys.modules, {
                 "pywinauto": types.ModuleType("pywinauto"),
                 "pywinauto.keyboard": keyboard,
             }), patch("tools.desktop.time.sleep"):
            result = self.tool.send_shortcut("^a^x", "cut all text")

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])
        self.assertEqual(result.data["cut_characters"], len("sample text"))
        self.assertEqual(
            [call.args[0] for call in keyboard.send_keys.call_args_list],
            ["^a", "^x"],
        )
        verify.assert_called_once_with(10)

    def test_cut_does_not_claim_success_without_clipboard_update(self):
        window = MagicMock()
        self.tool._last_window_info = {"handle": 123, "title": "Notepad"}
        keyboard = types.ModuleType("pywinauto.keyboard")
        keyboard.send_keys = MagicMock()

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_clipboard_sequence_number", return_value=10), \
             patch.object(self.tool, "_verify_copy_to_clipboard", return_value=None), \
             patch.dict(sys.modules, {
                 "pywinauto": types.ModuleType("pywinauto"),
                 "pywinauto.keyboard": keyboard,
             }):
            result = self.tool.send_shortcut("^a^x", "cut all text")

        self.assertFalse(result.success)
        self.assertIn("couldn't verify", result.message.lower())

    def test_copy_shortcut_reports_success_only_after_clipboard_changes(self):
        window = MagicMock()
        self.tool._last_window_info = {"handle": 123, "title": "Notepad"}
        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_clipboard_sequence_number", return_value=10), \
             patch.object(self.tool, "_verify_copy_to_clipboard", return_value="copied sample text") as verify, \
             patch.dict(sys.modules, {
                 "pywinauto": types.ModuleType("pywinauto"),
                 "pywinauto.keyboard": types.ModuleType("pywinauto.keyboard"),
             }):
            sys.modules["pywinauto.keyboard"].send_keys = MagicMock()
            result = self.tool.send_shortcut("^a^c", "copy all text")

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])
        self.assertEqual(result.data["copied_characters"], len("copied sample text"))
        verify.assert_called_once_with(10)

    def test_copy_shortcut_does_not_claim_success_without_clipboard_update(self):
        window = MagicMock()
        self.tool._last_window_info = {"handle": 123, "title": "Notepad"}
        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_clipboard_sequence_number", return_value=10), \
             patch.object(self.tool, "_verify_copy_to_clipboard", return_value=None), \
             patch.dict(sys.modules, {
                 "pywinauto": types.ModuleType("pywinauto"),
                 "pywinauto.keyboard": types.ModuleType("pywinauto.keyboard"),
             }):
            sys.modules["pywinauto.keyboard"].send_keys = MagicMock()
            result = self.tool.send_shortcut("^c", "copy all text")

        self.assertFalse(result.success)
        self.assertIn("couldn't verify", result.message.lower())

    def test_document_shortcut_can_open_a_new_dialog(self):
        window = MagicMock()
        window.is_visible.return_value = True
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
        }), patch("tools.desktop.sys.platform", "win32"), patch.object(
            self.tool, "_focus_target_window", return_value=(True, None)
        ):
            result = self.tool.send_shortcut("^o", "open document")
        self.assertTrue(result.success)
        keyboard.send_keys.assert_called_once_with("^o")

    def test_sensitive_click_requires_confirmation(self):
        window = MagicMock()
        window.is_visible.return_value = True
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
        window.is_visible.return_value = True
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
        window.is_visible.return_value = True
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


    def test_control_name_normalization_handles_menu_and_button_suffixes(self):
        cases = {
            "the File menu": "file",
            "File": "file",
            "Save button": "save",
            "the Edit menu item": "edit",
            "View...": "view",
        }
        for supplied, expected in cases.items():
            with self.subTest(supplied=supplied):
                self.assertEqual(
                    self.tool._normalize_control_name(supplied), expected
                )

    def test_click_file_menu_matches_visible_file_control(self):
        window = MagicMock()
        window.is_visible.return_value = True
        window.window_text.return_value = "Untitled - Notepad"
        control = MagicMock()
        control.window_text.return_value = "File"
        control.element_info.control_type = "MenuItem"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.click_control("the File menu")

        self.assertTrue(result.success)
        self.assertEqual(result.data["control"], "file")
        control.click_input.assert_called_once()

    def test_click_control_can_use_accessible_name_when_window_text_is_empty(self):
        window = MagicMock()
        window.window_text.return_value = "Editor"
        control = MagicMock()
        control.window_text.return_value = ""
        control.element_info.name = "Save"
        control.element_info.control_type = "Button"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.click_control("Save button")

        self.assertTrue(result.success)
        control.click_input.assert_called_once()

    def test_mouse_action_commands_are_recognized_and_parsed(self):
        cases = {
            "Right-click on the File menu": {
                "action": "right_click", "target": "the File menu"
            },
            "Double-click the Save button": {
                "action": "double_click", "target": "the Save button"
            },
            "Scroll down in the document by 4 notches": {
                "action": "scroll", "direction": "down",
                "target": "the document", "amount": 4
            },
            "Please scroll up": {
                "action": "scroll", "direction": "up",
                "target": None, "amount": 3
            },
        }
        with patch("tools.desktop.sys.platform", "win32"):
            for command, expected in cases.items():
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))
                    self.assertEqual(
                        self.tool._mouse_action_request(command), expected
                    )

    def test_mouse_parser_normalizes_document_location_phrases(self):
        cases = {
            "Right-click in the main document body": {
                "action": "right_click", "target": "the main document body"
            },
            "Right click inside the document": {
                "action": "right_click", "target": "the document"
            },
            "Double-click within the main editing area": {
                "action": "double_click", "target": "the main editing area"
            },
            "Scroll down within the document by 3 notches": {
                "action": "scroll", "direction": "down",
                "target": "the document", "amount": 3
            },
        }
        with patch("tools.desktop.sys.platform", "win32"):
            for command, expected in cases.items():
                with self.subTest(command=command):
                    self.assertTrue(self.tool.can_handle(command))
                    self.assertEqual(
                        self.tool._mouse_action_request(command), expected
                    )

    def test_main_document_body_prefers_unique_uia_document_control(self):
        from types import SimpleNamespace

        window = MagicMock()
        controls = []
        for name, kind in (
            ("Header editor", "Edit"),
            ("Primary page", "Document"),
            ("Comment editor", "Edit"),
        ):
            control = MagicMock()
            control.window_text.return_value = name
            control.element_info.name = name
            control.element_info.control_type = kind
            control.is_visible.return_value = True
            control.is_enabled.return_value = True
            control.rectangle.return_value = SimpleNamespace(
                left=0, top=0, right=100, bottom=100
            )
            controls.append(control)
        window.descendants.return_value = controls

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Word"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.perform_mouse_action(
                action="right_click", target="main document body"
            )

        self.assertTrue(result.success)
        controls[1].click_input.assert_called_once_with(button="right")
        controls[0].click_input.assert_not_called()
        controls[2].click_input.assert_not_called()

    def test_main_document_body_uses_only_clearly_dominant_edit_surface(self):
        from types import SimpleNamespace

        window = MagicMock()
        controls = []
        for name, rect in (
            ("Primary editor", SimpleNamespace(left=0, top=0, right=1000, bottom=800)),
            ("Auxiliary editor", SimpleNamespace(left=0, top=0, right=200, bottom=100)),
        ):
            control = MagicMock()
            control.window_text.return_value = name
            control.element_info.name = name
            control.element_info.control_type = "Edit"
            control.is_visible.return_value = True
            control.is_enabled.return_value = True
            control.rectangle.return_value = rect
            controls.append(control)
        window.descendants.return_value = controls

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Word"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.perform_mouse_action(
                action="right_click", target="main document body"
            )

        self.assertTrue(result.success)
        controls[0].click_input.assert_called_once_with(button="right")
        controls[1].click_input.assert_not_called()

    def test_main_document_body_does_not_guess_between_similar_edit_surfaces(self):
        from types import SimpleNamespace

        window = MagicMock()
        controls = []
        for name in ("Editor one", "Editor two"):
            control = MagicMock()
            control.window_text.return_value = name
            control.element_info.name = name
            control.element_info.control_type = "Edit"
            control.is_visible.return_value = True
            control.is_enabled.return_value = True
            control.rectangle.return_value = SimpleNamespace(
                left=0, top=0, right=500, bottom=400
            )
            controls.append(control)
        window.descendants.return_value = controls

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Word"):
            result = self.tool.perform_mouse_action(
                action="right_click", target="main document body"
            )

        self.assertFalse(result.success)
        self.assertIn("2 visible controls", result.message)
        for control in controls:
            control.click_input.assert_not_called()

    def test_scroll_rejects_unbounded_notch_counts(self):
        self.assertIsNone(
            self.tool._mouse_action_request("scroll down by 100 notches")
        )

    def test_right_click_targets_one_accessible_control(self):
        window = MagicMock()
        window.window_text.return_value = "Notepad"
        control = MagicMock()
        control.window_text.return_value = "File"
        control.element_info.name = "File"
        control.element_info.control_type = "MenuItem"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.perform_mouse_action(
                action="right_click", target="File"
            )

        self.assertTrue(result.success)
        self.assertTrue(result.data["interaction_dispatched"])
        self.assertFalse(result.data["verified"])
        control.click_input.assert_called_once_with(button="right")

    def test_right_click_resolves_generic_text_area_to_edit_control(self):
        window = MagicMock()
        control = MagicMock()
        control.window_text.return_value = "Text Editor"
        control.element_info.name = "Text Editor"
        control.element_info.control_type = "Edit"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Notepad"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.perform_mouse_action(
                action="right_click", target="the text area"
            )

        self.assertTrue(result.success)
        self.assertTrue(result.data["interaction_dispatched"])
        control.click_input.assert_called_once_with(button="right")

    def test_generic_text_area_target_rejects_multiple_edit_controls(self):
        window = MagicMock()
        controls = []
        for name in ("Editor one", "Editor two"):
            control = MagicMock()
            control.window_text.return_value = name
            control.element_info.name = name
            control.element_info.control_type = "Edit"
            control.is_visible.return_value = True
            control.is_enabled.return_value = True
            controls.append(control)
        window.descendants.return_value = controls

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Editor"):
            result = self.tool.perform_mouse_action(
                action="right_click", target="text area"
            )

        self.assertFalse(result.success)
        self.assertIn("2 visible controls", result.message)
        for control in controls:
            control.click_input.assert_not_called()

    def test_right_click_verifies_a_visible_ui_change(self):
        window = MagicMock()
        control = MagicMock()
        control.window_text.return_value = "Open"
        control.element_info.name = "Open"
        control.element_info.control_type = "MenuItem"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(
            self.tool, "_active_window",
            side_effect=[(window, None), (window, None)],
        ), patch.object(self.tool, "_window_title", return_value="Editor"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_visible_ui_snapshot", side_effect=[("before",), ("after",)]):
            result = self.tool.perform_mouse_action(
                action="right_click", target="Open"
            )

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])
        self.assertIn("visible UI", result.message)

    def test_double_click_uses_accessible_target(self):
        window = MagicMock()
        control = MagicMock()
        control.window_text.return_value = "NEXUS Phase 2 Test.txt"
        control.element_info.name = "NEXUS Phase 2 Test.txt"
        control.element_info.control_type = "ListItem"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="File Explorer"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)):
            result = self.tool.perform_mouse_action(
                action="double_click", target="NEXUS Phase 2 Test.txt"
            )

        self.assertTrue(result.success)
        self.assertTrue(result.data["interaction_dispatched"])
        control.double_click_input.assert_called_once_with()

    def test_mouse_targeting_rejects_ambiguous_controls(self):
        window = MagicMock()
        controls = []
        for _ in range(2):
            control = MagicMock()
            control.window_text.return_value = "Open"
            control.element_info.name = "Open"
            control.element_info.control_type = "Button"
            control.is_visible.return_value = True
            control.is_enabled.return_value = True
            controls.append(control)
        window.descendants.return_value = controls

        with patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Editor"):
            result = self.tool.perform_mouse_action(
                action="double_click", target="Open"
            )

        self.assertFalse(result.success)
        self.assertIn("2 visible controls", result.message)
        for control in controls:
            control.double_click_input.assert_not_called()

    def test_scroll_reports_verified_position_change(self):
        from types import SimpleNamespace

        window = MagicMock()
        window.rectangle.return_value = SimpleNamespace(
            left=0, top=0, right=800, bottom=600
        )
        mouse = types.ModuleType("pywinauto.mouse")
        mouse.scroll = MagicMock()
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []

        with patch.dict(sys.modules, {
            "pywinauto": pywinauto,
            "pywinauto.mouse": mouse,
        }), patch.object(self.tool, "_active_window", return_value=(window, None)), \
             patch.object(self.tool, "_window_title", return_value="Document"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(self.tool, "_vertical_scroll_percent", side_effect=[20.0, 35.0]):
            result = self.tool.perform_mouse_action(
                action="scroll", direction="down", amount=3
            )

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])
        mouse.scroll.assert_called_once_with(coords=(400, 300), wheel_dist=-3)

    def test_window_switch_verifies_the_requested_application(self):
        window = MagicMock()
        window.handle = 456
        window.window_text.return_value = "Notepad - Notes"
        window.is_visible.return_value = True
        desktop = MagicMock()
        desktop.windows.return_value = [window]

        with patch.object(self.tool, "_desktop", return_value=desktop), \
             patch.object(self.tool, "_foreground_window_handle", return_value=456), \
             patch.object(
                 self.tool, "_native_foreground_details",
                 return_value=("Notepad - Notes", 4321)
             ):
            result = self.tool.switch_to_window("Notepad")

        self.assertTrue(result.success)
        self.assertTrue(result.data["verified"])
        self.assertEqual(result.data["process_id"], 4321)
        window.set_focus.assert_called_once()

    def test_window_switch_refuses_ambiguous_application_titles(self):
        windows = []
        for title in ("Notes - Notepad", "Draft - Notepad"):
            window = MagicMock()
            window.window_text.return_value = title
            window.is_visible.return_value = True
            windows.append(window)
        desktop = MagicMock()
        desktop.windows.return_value = windows

        with patch.object(self.tool, "_desktop", return_value=desktop):
            result = self.tool.switch_to_window("Notepad")

        self.assertFalse(result.success)
        self.assertIn("More than one open window", result.message)
        for window in windows:
            window.set_focus.assert_not_called()

    def test_mouse_dispatch_without_observable_change_is_not_marked_verified(self):
        window = MagicMock()
        control = MagicMock()
        control.window_text.return_value = "Open"
        control.element_info.name = "Open"
        control.element_info.control_type = "MenuItem"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        window.descendants.return_value = [control]

        with patch.object(
            self.tool, "_active_window", side_effect=[(window, None), (window, None)]
        ), patch.object(self.tool, "_window_title", return_value="Editor"), \
             patch.object(self.tool, "_focus_target_window", return_value=(True, None)), \
             patch.object(
                 self.tool, "_visible_ui_snapshot",
                 side_effect=[("same",), ("same",)]
             ):
            result = self.tool.perform_mouse_action(
                action="right_click", target="Open"
            )

        self.assertTrue(result.success)
        self.assertTrue(result.data["interaction_dispatched"])
        self.assertFalse(result.data["verified"])
        self.assertIn("couldn't verify", result.message.lower())

    def test_document_filename_resolves_from_documents_folder(self):
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            work = root / "work"
            documents = home / "Documents"
            documents.mkdir(parents=True)
            work.mkdir()
            document = documents / "NEXUS Phase 2 Test.txt"
            document.write_text("NEXUS file lookup test", encoding="utf-8")

            with patch.object(Path, "home", return_value=home), \
                 patch.object(Path, "cwd", return_value=work):
                resolved = self.tool._resolve_document_path(
                    "NEXUS Phase 2 Test.txt"
                )

            self.assertEqual(resolved, document.resolve())




    def test_hand_click_targets_desktop_or_other_app_without_active_window_guard(self):
        for label, control_type in (
            ("NEXUS Phase 2 Test.txt", "ListItem"),
            ("Google Chrome", "Button"),
        ):
            with self.subTest(control_type=control_type):
                control = MagicMock()
                control.window_text.return_value = label
                control.element_info.control_type = control_type
                control.is_visible.return_value = True
                control.is_enabled.return_value = True
                parent = MagicMock()
                parent.window_text.return_value = "Desktop" if control_type == "ListItem" else "Taskbar"
                control.top_level_parent.return_value = parent

                desktop = MagicMock()
                desktop.from_point.return_value = control
                mouse = types.ModuleType("pywinauto.mouse")
                mouse.click = MagicMock()
                pywinauto = types.ModuleType("pywinauto")
                pywinauto.__path__ = []

                with patch.dict(sys.modules, {
                    "pywinauto": pywinauto,
                    "pywinauto.mouse": mouse,
                }), patch.object(self.tool, "_desktop", return_value=desktop), \
                     patch.object(self.tool, "_normalized_screen_point", return_value=(50, 50)), \
                     patch.object(self.tool, "_active_window", side_effect=AssertionError("must not require active window")), \
                     patch.object(self.tool, "_focus_target_window", side_effect=AssertionError("must not refocus old window")), \
                     patch("tools.desktop.sys.platform", "win32"):
                    result = self.tool.click_pointer_normalized(0.5, 0.5)

                self.assertTrue(result.success, result.message)
                self.assertTrue(result.data["interaction_dispatched"])
                self.assertEqual(result.data["window_title"], parent.window_text.return_value)
                mouse.click.assert_called_once_with(button="left", coords=(50, 50))

    def test_hand_click_still_blocks_sensitive_controls_across_desktop(self):
        control = MagicMock()
        control.window_text.return_value = "Send message"
        control.element_info.control_type = "Button"
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        desktop = MagicMock()
        desktop.from_point.return_value = control
        mouse = types.ModuleType("pywinauto.mouse")
        mouse.click = MagicMock()
        pywinauto = types.ModuleType("pywinauto")
        pywinauto.__path__ = []

        with patch.dict(sys.modules, {
            "pywinauto": pywinauto,
            "pywinauto.mouse": mouse,
        }), patch.object(self.tool, "_desktop", return_value=desktop), \
             patch.object(self.tool, "_normalized_screen_point", return_value=(50, 50)), \
             patch("tools.desktop.sys.platform", "win32"):
            result = self.tool.click_pointer_normalized(0.5, 0.5)

        self.assertFalse(result.success)
        self.assertIn("sensitive action", result.message.lower())
        mouse.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
