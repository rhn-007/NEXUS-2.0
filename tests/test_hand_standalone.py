import io
import unittest
from unittest.mock import patch

from hand_control import standalone
from hand_control.settings import HandSettings


class StandaloneTests(unittest.TestCase):
    def test_refuses_to_run_outside_windows(self):
        with patch.object(standalone.os, "name", "posix"):
            self.assertEqual(standalone.main([]), 2)

    def test_spatial_only_has_no_desktop_backend(self):
        seen = {}

        def fake_ui(host, *, spatial_only, parent_closed):
            seen["desktop"] = host.dispatcher.desktop
            return 0

        with patch.object(standalone.os, "name", "nt"), \
             patch("hand_control.host.load_settings", return_value=HandSettings()), \
             patch.object(standalone, "run_ui", fake_ui):
            self.assertEqual(standalone.main(["--spatial-only"]), 0)
        self.assertIsNone(seen["desktop"])

    def test_parent_closing_the_pipe_requests_shutdown(self):
        self.assertTrue(standalone.watch_parent(io.StringIO("")).wait(2))


if __name__ == "__main__":
    unittest.main()
