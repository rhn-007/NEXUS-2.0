import json
import os
import tempfile
import unittest
from unittest.mock import patch

from tools.base import BaseTool
from tools.registry import ToolRegistry
from tools.router import ToolRouter
from core.agent_loop import AgentLoop
from core.task_manager import TaskManager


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


class StructuredSumTool(BaseTool):
    name = "sum"
    description = "Adds two integers."
    parameters = {
        "type": "object",
        "properties": {
            "left": {"type": "integer"},
            "right": {"type": "integer"},
        },
        "required": ["left", "right"],
        "additionalProperties": False,
    }

    def can_handle(self, query):
        return str(query).lower().startswith("calculate")

    def execute(self, left, right):
        return f"Sum: {left + right}"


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
        self.temp_directory = tempfile.TemporaryDirectory()
        self.manager = TaskManager(os.path.join(self.temp_directory.name, "agent-tests.db"))
        self.agent = AgentLoop(
            router=self.router,
            model_url="http://localhost:11434/api/chat",
            model="test-model",
            task_manager=self.manager,
            max_turns=4,
        )

    def tearDown(self):
        self.router.close(wait=True)
        self.manager.close()
        self.temp_directory.cleanup()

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

    def test_agent_executes_multiple_tools_for_a_multi_outcome_task(self):
        class ReportTool(BaseTool):
            name = "report"
            description = "Prepares a short report from the supplied request."
            category = "writing"

            def __init__(self):
                self.calls = []

            def can_handle(self, query):
                return "prepare report" in str(query).lower()

            def execute(self, query):
                self.calls.append(query)
                return "Report prepared."

        report_tool = ReportTool()
        self.registry.register(report_tool)
        request = "Do something useful and prepare a report about the result."
        decisions = [
            {"decision": "tool", "tool": "echo",
             "arguments": {"query": "do something useful"}},
            {"decision": "tool", "tool": "report",
             "arguments": {"query": "prepare report about the result"}},
            {"decision": "final",
             "message": "The requested operation was completed and the report was prepared."},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run(request)

        self.assertTrue(result.success, result.message)
        self.assertEqual(len(self.tool.calls), 1)
        self.assertEqual(report_tool.calls, ["prepare report about the result"])
        self.assertIn("could not independently verify", result.message)

    def test_agent_system_prompt_has_no_task_specific_completion_rules(self):
        prompt = self.agent._system_message(self.agent._tool_catalog(), self.agent.max_turns)
        self.assertNotIn("agent_calculator", prompt)
        self.assertNotIn("CPU and memory", prompt)
        self.assertIn("complete request", prompt)
        self.assertIn("multiple tools", prompt)
        self.assertIn("web_research", prompt)
        self.assertIn("source names, URLs", prompt)
        self.assertIn("remaining requested calculations", prompt)

    def test_explicit_postcondition_evidence_is_reported_as_verified(self):
        self.tool.verify = lambda arguments, response: {
            "verified": True,
            "evidence": "The tool's postcondition check passed.",
        }
        decisions = [
            {"decision": "tool", "tool": "echo",
             "arguments": {"query": "do something useful"}},
            {"decision": "final", "message": "The result is confirmed."},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run("please do something useful")

        self.assertTrue(result.success)
        self.assertNotIn("could not independently verify", result.message)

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

    def test_agent_execution_and_trace_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(os.path.join(directory, "agent.db"))
            agent = AgentLoop(
                router=self.router,
                model_url="http://localhost:11434/api/chat",
                model="test-model",
                task_manager=manager,
                max_turns=3,
            )
            decisions = [
                {"decision": "tool", "tool": "echo",
                 "arguments": {"query": "do something useful"}},
                {"decision": "final", "message": "The tool reported completion."},
            ]
            try:
                with patch(
                    "core.agent_loop.requests.post",
                    side_effect=[FakeResponse(item) for item in decisions],
                ):
                    result = agent.run("please do something useful")
                tasks = manager.list_tasks(1)
                self.assertTrue(result.success, result.message)
                self.assertEqual(tasks[0]["status"], "completed")
                self.assertEqual(tasks[0]["steps"][0]["status"], "completed")
                traces = manager.get_agent_traces(tasks[0]["task_id"])
                self.assertEqual(len(traces), 1)
                self.assertEqual(traces[0]["tool_name"], "echo")
            finally:
                manager.close()

    def test_tool_is_not_started_when_step_state_cannot_be_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(os.path.join(directory, "failed-start.db"))
            agent = AgentLoop(
                router=self.router,
                model_url="http://localhost:11434/api/chat",
                model="test-model",
                task_manager=manager,
                max_turns=2,
            )
            try:
                with patch.object(manager, "start_step", return_value=False):
                    with patch(
                        "core.agent_loop.requests.post",
                        return_value=FakeResponse({
                            "decision": "tool",
                            "tool": "echo",
                            "arguments": {"query": "do something useful"},
                        }),
                    ):
                        result = agent.run("please do something useful")
                self.assertFalse(result.success)
                self.assertEqual(self.tool.calls, [])
                self.assertEqual(manager.list_tasks(1)[0]["status"], "failed")
            finally:
                manager.close()

    def test_explicit_resume_runs_only_a_never_started_agent_step(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(os.path.join(directory, "resume.db"))
            try:
                task_id = manager.create_task(
                    "please do something useful",
                    [type("Step", (), {
                        "action": "tool:echo",
                        "value": json.dumps({"query": "do something useful"}),
                        "command": "please do something useful",
                    })()],
                )
                result = AgentLoop(
                    router=self.router,
                    model_url="http://localhost:11434/api/chat",
                    model="test-model",
                    task_manager=manager,
                ).resume_latest()
                task = manager.get_task(task_id)
                self.assertTrue(result.success)
                self.assertEqual(task["status"], "completed")
                self.assertEqual(task["steps"][0]["status"], "completed")
                self.assertEqual(len(self.tool.calls), 1)
            finally:
                manager.close()

    def test_explicit_resume_refuses_a_task_with_a_running_step(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(os.path.join(directory, "resume.db"))
            try:
                task_id = manager.create_task(
                    "please do something useful",
                    [type("Step", (), {
                        "action": "tool:echo",
                        "value": json.dumps({"query": "do something useful"}),
                        "command": "please do something useful",
                    })()],
                )
                manager.start_step(task_id, 0)
                result = AgentLoop(
                    router=self.router,
                    model_url="http://localhost:11434/api/chat",
                    model="test-model",
                    task_manager=manager,
                ).resume_latest()
                self.assertFalse(result.success)
                self.assertEqual(self.tool.calls, [])
            finally:
                manager.close()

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

    def test_structured_tool_arguments_use_separate_match_query(self):
        self.registry.register(StructuredSumTool())
        decisions = [
            {
                "decision": "tool",
                "tool": "sum",
                "arguments": {"left": 3, "right": 4},
                "match_query": "calculate 3 plus 4",
            },
            {"decision": "final", "message": "The sum tool reported seven."},
        ]
        with patch(
            "core.agent_loop.requests.post",
            side_effect=[FakeResponse(item) for item in decisions],
        ):
            result = self.agent.run("please add three and four")

        self.assertTrue(result.success)
        self.assertIn("could not independently verify", result.message)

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

    def test_tool_is_not_executed_when_step_cannot_be_started(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(os.path.join(directory, "blocked.db"))
            agent = AgentLoop(
                router=self.router,
                model_url="http://localhost:11434/api/chat",
                model="test-model",
                task_manager=manager,
                max_turns=2,
            )
            decision = {
                "decision": "tool",
                "tool": "echo",
                "arguments": {"query": "do something useful"},
            }
            try:
                with patch.object(manager, "start_step", return_value=False), patch(
                    "core.agent_loop.requests.post",
                    return_value=FakeResponse(decision),
                ):
                    result = agent.run("please do something useful")
                self.assertFalse(result.success)
                self.assertTrue(result.handled)
                self.assertEqual(self.tool.calls, [])
                task = manager.list_tasks(1)[0]
                self.assertEqual(task["status"], "failed")
            finally:
                manager.close()


    def test_agent_stops_after_tool_when_final_step_state_cannot_be_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = TaskManager(os.path.join(directory, "finish-failure.db"))
            agent = AgentLoop(
                router=self.router,
                model_url="http://localhost:11434/api/chat",
                model="test-model",
                task_manager=manager,
                max_turns=2,
            )
            decision = {
                "decision": "tool",
                "tool": "echo",
                "arguments": {"query": "do something useful"},
            }
            try:
                with patch.object(manager, "finish_step", return_value=False), patch(
                    "core.agent_loop.requests.post",
                    return_value=FakeResponse(decision),
                ):
                    result = agent.run("please do something useful")
                self.assertFalse(result.success)
                self.assertTrue(result.handled)
                self.assertEqual(len(self.tool.calls), 1, result.message)
                self.assertIn("will not be replayed automatically", result.message)
                self.assertEqual(manager.list_tasks(1)[0]["status"], "failed")
            finally:
                manager.close()


if __name__ == "__main__":
    unittest.main()
