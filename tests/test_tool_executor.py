import time
import unittest
from tools.base import BaseTool
from tools.executor import ToolExecutor
from tools.registry import ToolRegistry
from tools.response import ToolResponse

class EchoTool:
    name = "echo"
    description = "Echo a query."
    def execute(self, query): return query

class SumTool(BaseTool):
    name = "sum"
    description = "Add two integers."
    parameters = {"type":"object","properties":{"left":{"type":"integer"},"right":{"type":"integer"}},"required":["left","right"],"additionalProperties":False}
    def can_handle(self, query): return False
    def execute(self, left, right): return ToolResponse.success(str(left + right), {"value": left + right})

class BoundedTool(BaseTool):
    name = "bounded"
    description = "A tool with constrained structured arguments."
    parameters = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["read", "inspect"]},
            "count": {"type": "integer", "minimum": 1, "maximum": 3},
        },
        "required": ["mode", "count"],
        "additionalProperties": False,
    }
    def can_handle(self, query): return False
    def execute(self, mode, count): return f"{mode}:{count}"


class ProtectedTool(SumTool):
    name = "protected"
    requires_confirmation = True
    required_capabilities = ("system_control",)

class SlowTool(EchoTool):
    name = "slow"
    timeout_seconds = 0.03
    def execute(self, query):
        time.sleep(0.1)
        return query

class BrokenTool(EchoTool):
    name = "broken"
    def execute(self, query): raise RuntimeError("expected failure")

class ToolExecutorTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        for tool in (EchoTool(), SumTool(), BoundedTool(), ProtectedTool(), SlowTool(), BrokenTool()): self.registry.register(tool)
        self.executor = ToolExecutor(self.registry)
    def tearDown(self): self.executor.close(wait=True)
    def test_legacy_query_tool(self):
        result = self.executor.execute("echo", query="hello")
        self.assertTrue(result.success); self.assertEqual(result.message, "hello")
    def test_structured_dispatch(self):
        result = self.executor.execute("sum", {"left": 4, "right": 7})
        self.assertTrue(result.success); self.assertEqual(result.data["value"], 11)
    def test_enum_constraint_is_enforced(self):
        result = self.executor.execute("bounded", {"mode": "delete", "count": 1})
        self.assertFalse(result.success)
        self.assertIn("allowed values", result.message)

    def test_numeric_bounds_are_enforced(self):
        result = self.executor.execute("bounded", {"mode": "read", "count": 4})
        self.assertFalse(result.success)
        self.assertIn("maximum value", result.message)

    def test_oversized_arguments_are_rejected_before_execution(self):
        result = self.executor.execute("echo", {"query": "x" * 17000})
        self.assertFalse(result.success)
        self.assertIn("16 KB safety limit", result.message)

    def test_non_json_arguments_are_rejected(self):
        result = self.executor.execute("echo", {"query": object()})
        self.assertFalse(result.success)
        self.assertIn("JSON-compatible", result.message)

    def test_missing_required_argument(self):
        self.assertIn("Missing required", self.executor.execute("sum", {"left": 4}).message)
    def test_unknown_argument(self):
        self.assertIn("Unexpected argument", self.executor.execute("sum", {"left": 4, "right": 7, "extra": 1}).message)
    def test_argument_type(self):
        self.assertIn("must be a integer", self.executor.execute("sum", {"left": "4", "right": 7}).message)
    def test_capability_gate(self):
        result = self.executor.execute("protected", {"left": 1, "right": 2}, approve=True)
        self.assertIn("Missing required tool capabilities", result.message)
    def test_confirmation_gate(self):
        result = self.executor.execute("protected", {"left": 1, "right": 2}, granted_capabilities={"system_control"})
        self.assertIn("Approval required", result.message)
    def test_approval_callback(self):
        result = self.executor.execute("protected", {"left": 1, "right": 2}, granted_capabilities={"system_control"}, approve=lambda spec: True)
        self.assertTrue(result.success)
    def test_exception_normalization(self):
        result = self.executor.execute("broken", query="x")
        self.assertFalse(result.success); self.assertIn("expected failure", result.message)
    def test_legacy_timeout_metadata_is_preserved(self):
        self.assertEqual(self.registry.get_spec("slow").timeout_seconds, 0.03)
    def test_timeout_is_not_retried(self):
        result = self.executor.execute("slow", query="x")
        self.assertFalse(result.success); self.assertIn("will not be retried automatically", result.message)
    def test_unknown_tool(self):
        self.assertFalse(self.executor.execute("missing", query="x").success)
    def test_closed_executor(self):
        self.executor.close(wait=True)
        self.assertFalse(self.executor.execute("echo", query="x").success)

    def test_tool_raised_timeout_is_not_reported_as_worker_wait_timeout(self):
        class SelfTimeoutTool(EchoTool):
            name = "self_timeout"
            def execute(self, query):
                raise TimeoutError("internal deadline expired")

        self.registry.register(SelfTimeoutTool())
        result = self.executor.execute("self_timeout", query="x")
        self.assertFalse(result.success)
        self.assertIn("raised a timeout", result.message)
        self.assertNotIn("may still be running", result.message)

    def test_non_finite_numbers_are_rejected(self):
        result = self.executor.execute("sum", {"left": float("nan"), "right": 2})
        self.assertFalse(result.success)
        self.assertIn("finite number", result.message)

    def test_nested_non_finite_numbers_are_rejected(self):
        result = self.executor.execute(
            "sum", {"left": 1, "right": 2, "metadata": {"values": [float("inf")]}}
        )
        self.assertFalse(result.success)
        self.assertIn("finite number", result.message)

    def test_unsupported_schema_types_are_rejected(self):
        error = ToolExecutor._validate_value(
            "value", "anything", {"type": "unsupported-type"}
        )
        self.assertIsNotNone(error)

if __name__ == "__main__": unittest.main()