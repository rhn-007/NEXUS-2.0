import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.registry import ToolRegistry
from tools.router import ToolRouter


class FakeTool:
    def __init__(self, name, matches, result=None):
        self.name = name
        self.description = name
        self.matches = matches
        self.result = result or f"{name} completed"

    def can_handle(self, text):
        return self.matches(text)

    def execute(self, text):
        return self.result


class ToolRouterExecutorTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.router = ToolRouter(self.registry)

    def tearDown(self):
        self.router.close(wait=True)

    def test_browser_keeps_priority_over_application(self):
        calls = []
        browser = FakeTool(
            "browser", lambda text: True,
            result="browser result"
        )
        application = FakeTool(
            "application", lambda text: True,
            result="application result"
        )
        browser.execute = lambda text: calls.append("browser") or "browser result"
        application.execute = lambda text: calls.append("application") or "application result"
        self.registry.register(browser)
        self.registry.register(application)

        result = self.router.execute("open youtube")

        self.assertTrue(result.success)
        self.assertEqual(result.message, "browser result")
        self.assertEqual(calls, ["browser"])

    def test_application_keeps_priority_over_general_tools(self):
        calls = []
        application = FakeTool(
            "application", lambda text: True,
            result="application result"
        )
        general = FakeTool(
            "general", lambda text: True,
            result="general result"
        )
        application.execute = lambda text: calls.append("application") or "application result"
        general.execute = lambda text: calls.append("general") or "general result"
        self.registry.register(application)
        self.registry.register(general)

        result = self.router.execute("launch my editor")

        self.assertTrue(result.success)
        self.assertEqual(result.message, "application result")
        self.assertEqual(calls, ["application"])

    def test_general_registered_tool_runs_through_executor(self):
        tool = FakeTool(
            "research", lambda text: text.startswith("research "),
            result="Research completed."
        )
        self.registry.register(tool)

        result = self.router.execute("research robotics")

        self.assertTrue(result.success)
        self.assertTrue(result.handled)
        self.assertEqual(result.message, "Research completed.")

    def test_executor_failure_is_reported_as_handled_failure(self):
        tool = FakeTool(
            "research", lambda text: True,
            result=None
        )
        tool.execute = lambda text: None
        self.registry.register(tool)

        result = self.router.execute("do research")

        self.assertFalse(result.success)
        self.assertTrue(result.handled)
        self.assertIn("returned no result", result.message)

    def test_named_tool_dispatch_uses_executor_after_matcher_approval(self):
        tool = FakeTool("research", lambda text: "robotics" in text,
                        result="Research result.")
        self.registry.register(tool)
        result = self.router.execute_named(
            "research", {"query": "research robotics"},
            match_query="research robotics"
        )
        self.assertTrue(result.success)
        self.assertTrue(result.handled)
        self.assertEqual(result.message, "Research result.")

    def test_named_tool_dispatch_rejects_matcher_mismatch(self):
        tool = FakeTool("research", lambda text: False,
                        result="Must not execute.")
        self.registry.register(tool)
        result = self.router.execute_named(
            "research", {"query": "anything"},
            match_query="unrelated request"
        )
        self.assertFalse(result.success)
        self.assertTrue(result.handled)
        self.assertEqual(tool.result, "Must not execute.")

    def test_unmatched_request_is_not_handled(self):
        self.registry.register(
            FakeTool("research", lambda text: False)
        )

        result = self.router.execute("tell me something interesting")

        self.assertFalse(result.success)
        self.assertFalse(result.handled)


if __name__ == "__main__":
    unittest.main()
