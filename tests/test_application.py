"""Tests for installed-application discovery and safe launching."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.application import ApplicationTool, normalize_name


class ApplicationNameTests(unittest.TestCase):

    def test_normalization_handles_branding_and_extensions(self):
        self.assertEqual(normalize_name("Microsoft Word.lnk"), "microsoft word")
        self.assertEqual(normalize_name("Visual Studio Code.exe"), "visual studio code")

    def test_unknown_app_is_not_claimed_as_supported(self):
        tool = ApplicationTool()
        tool.applications = {}
        self.assertFalse(tool.can_handle("open an application that is not installed"))
        result = tool.execute("open an application that is not installed")
        self.assertFalse(result.success)

    def test_discovered_app_can_be_matched_by_display_name(self):
        tool = ApplicationTool()
        tool.applications = {}
        tool._add_application(
            tool.applications, "Visual Studio Code", r"C:\Apps\Code.exe", "executable"
        )
        self.assertTrue(tool.can_handle("launch visual studio code"))
        self.assertEqual(
            tool._find_application("visual studio code")["name"],
            "Visual Studio Code"
        )

    def test_ambiguous_partial_name_is_not_guessed(self):
        tool = ApplicationTool()
        tool.applications = {}
        tool._add_application(tool.applications, "Microsoft Word", "word.exe", "executable")
        tool._add_application(tool.applications, "Microsoft Works", "works.exe", "executable")
        self.assertIsNone(tool._find_application("microsoft wor"))

    def test_common_alias_maps_to_discovered_office_app(self):
        tool = ApplicationTool()
        tool.applications = {}
        tool._add_application(
            tool.applications, "Microsoft Word", r"C:\Apps\WINWORD.EXE", "executable"
        )
        tool.refresh_applications = lambda: None
        info = tool.applications["microsoft word"]
        info["aliases"].update(("word", "microsoft word"))
        self.assertIs(tool._find_application("word"), info)

    def test_launch_uses_discovered_executable_without_shell(self):
        tool = ApplicationTool()
        app = {
            "name": "Example Editor",
            "target": r"C:\Program Files\Example\editor.exe",
            "kind": "executable",
            "aliases": {"Example Editor"},
        }
        with patch("tools.application.Path.is_file", return_value=True), \
             patch("tools.application.subprocess.Popen") as popen:
            result = tool.open_application(app)
        self.assertTrue(result.success)
        popen.assert_called_once_with([app["target"]], shell=False)

    def test_packaged_app_uses_apps_folder_identity(self):
        tool = ApplicationTool()
        app = {
            "name": "Calculator",
            "target": "Vendor.Calculator_123!App",
            "kind": "app_id",
            "aliases": {"Calculator"},
        }
        with patch("tools.application.subprocess.Popen") as popen:
            result = tool.open_application(app)
        self.assertTrue(result.success)
        popen.assert_called_once_with(
            ["explorer.exe", r"shell:AppsFolder\Vendor.Calculator_123!App"],
            shell=False
        )

    def test_start_menu_shortcut_uses_startfile(self):
        tool = ApplicationTool()
        with tempfile.TemporaryDirectory() as directory:
            shortcut = Path(directory) / "Example App.lnk"
            shortcut.write_text("placeholder", encoding="utf-8")
            app = {
                "name": "Example App",
                "target": shortcut,
                "kind": "shortcut",
                "aliases": {"Example App"},
            }
            with patch("tools.application.os.startfile", create=True) as startfile:
                result = tool.open_application(app)
        self.assertTrue(result.success)
        startfile.assert_called_once_with(str(shortcut))


if __name__ == "__main__":
    unittest.main()
