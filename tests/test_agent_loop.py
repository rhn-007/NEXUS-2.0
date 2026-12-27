import json
import unittest
from unittest.mock import patch

from tools.base import BaseTool
from tools.registry import ToolRegistry
from tools.router import ToolRouter
from core.agent_loop import AgentLoop


class EchoTool(BaseTool):
    name = "echo"
    description = "Echo the query for testing."
    capabilities = ("text",)

    def __init__(self):
        self.calls = []

    def can_handle(self, query):
        return "do something" in str(query).lower()

    def execute(self, query):
        self.calls.append(query)
        return "Tool completed the requested operation."


class ProtectedTool(EchoTool):
    name = "protected"
    requires_confirmation = True


class FakeResponse:
    ok = True

    def __init__(self, decision):
        self.decision = decision

    def raise_for_status(self):
        return None

    def json(self):
        return {"message": {"content": json.dumps(self.decision)}}


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.tool = EchoTool()
        self.registry.register(self.tool)
        self.router = ToolRouter(self.registry)
        self.agent = AgentLoop(
            router=self.router,
            model_url="http://localhost:11434/api/chat",
            model="test-model",
            max_turns=4,
        )

    def tearDown(self):
        self.router.close(wait=True)

    def test_registered_tool_executes_then_agent_returns_grounded_final(self):
        decisions = [
            {"decision": "tool", "tool": "echo",
             "arguments": {"query": "do something useful"}},
            {"decision": "final", "message": "The tool reported completion."},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run("please do something useful")

        self.assertTrue(result.success)
        self.assertTrue(result.handled)
        self.assertEqual(len(self.tool.calls), 1)
        self.assertIn("could not independently verify", result.message)

    def test_identical_tool_call_is_never_executed_twice(self):
        tool_call = {
            "decision": "tool",
            "tool": "echo",
            "arguments": {"query": "do something useful"},
        }
        decisions = [
            tool_call,
            tool_call,
            {"decision": "final", "message": "The first tool attempt is recorded."},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run("please do something useful")

        self.assertTrue(result.success)
        self.assertEqual(len(self.tool.calls), 1)

    def test_tools_requiring_confirmation_are_not_offered_to_agent(self):
        self.registry.register(ProtectedTool())
        catalog = self.agent._tool_catalog()
        self.assertEqual([item["name"] for item in catalog], ["echo"])

    def test_model_cannot_select_an_unregistered_tool(self):
        with patch(
            "core.agent_loop.requests.post",
            return_value=FakeResponse({
                "decision": "tool",
                "tool": "run_shell",
                "arguments": {"query": "do something useful"},
            }),
        ):
            result = self.agent.run("please do something useful")

        self.assertIsNone(result)
        self.assertEqual(self.tool.calls, [])

    def test_agent_can_map_request_to_a_tool_native_query(self):
        self.tool.can_handle = lambda query: str(query).startswith("normalized:")
        decisions = [
            {"decision": "tool", "tool": "echo",
             "arguments": {"query": "normalized: do something useful"}},
            {"decision": "final", "message": "The tool reported completion."},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run("please do something useful")

        self.assertTrue(result.success)
        self.assertEqual(self.tool.calls, ["normalized: do something useful"])

    def test_tool_matcher_must_approve_original_request(self):
        self.tool.can_handle = lambda query: False
        decisions = [
            {"decision": "tool", "tool": "echo",
             "arguments": {"query": "do something useful"}},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run("please do something useful")

        self.assertIsNone(result)
        self.assertEqual(self.tool.calls, [])


if __name__ == "__main__":
    unittest.main()
