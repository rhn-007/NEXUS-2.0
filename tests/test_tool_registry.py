import unittest

from tools.base import BaseTool, ToolSpec
from tools.registry import ToolRegistry


class ExampleTool(BaseTool):
    name = "example"
    description = "An example tool."
    category = "testing"
    capabilities = ("text_search", "local_read")
    required_capabilities = ("read",)
    cost_estimate = 0.25
    latency_estimate = 1.5
    metadata = {"source": "test"}

    def can_handle(self, query):
        return bool(query)

    def execute(self, query):
        return query


class LegacyTool:
    name = "legacy"
    description = "A legacy tool."

    def can_handle(self, query):
        return bool(query)

    def execute(self, query):
        return query


class ToolSpecificationTests(unittest.TestCase):
    def test_base_tool_exposes_openjarvis_style_spec(self):
        spec = ExampleTool().spec

        self.assertIsInstance(spec, ToolSpec)
        self.assertEqual(spec.name, "example")
        self.assertEqual(spec.description, "An example tool.")
        self.assertEqual(spec.category, "testing")
        self.assertEqual(spec.capabilities, ["text_search", "local_read"])
        self.assertEqual(spec.required_capabilities, ["read"])
        self.assertEqual(spec.cost_estimate, 0.25)
        self.assertEqual(spec.latency_estimate, 1.5)
        self.assertEqual(spec.metadata, {"source": "test"})
        self.assertEqual(spec.parameters["required"], ["query"])

    def test_function_description_uses_spec(self):
        function = ExampleTool().to_openai_function()

        self.assertEqual(function["type"], "function")
        self.assertEqual(function["function"]["name"], "example")
        self.assertEqual(
            function["function"]["parameters"]["properties"]["query"]["type"],
            "string",
        )


class ToolRegistryDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.example = ExampleTool()
        self.registry.register(self.example)

    def test_get_spec_returns_registered_tool_spec(self):
        self.assertEqual(self.registry.get_spec("example").name, "example")

    def test_describe_tools_exposes_machine_readable_metadata(self):
        descriptions = self.registry.describe_tools()

        self.assertEqual(len(descriptions), 1)
        self.assertEqual(descriptions[0]["name"], "example")
        self.assertEqual(descriptions[0]["capabilities"], ["text_search", "local_read"])
        self.assertEqual(descriptions[0]["required_capabilities"], ["read"])

    def test_capability_filter_returns_only_matching_tools(self):
        self.registry.register(LegacyTool())

        self.assertEqual(
            [tool.name for tool in self.registry.find_by_capability("text_search")],
            ["example"],
        )
        self.assertEqual(
            [item["name"] for item in self.registry.describe_tools(["local_read"])],
            ["example"],
        )
        self.assertEqual(
            [item["name"] for item in self.registry.describe_tools(["LOCAL_READ"])],
            ["example"],
        )
        self.assertEqual(self.registry.describe_tools(["unknown"]), [])

    def test_legacy_tool_gets_a_compatible_fallback_spec(self):
        self.registry.register(LegacyTool())

        spec = self.registry.get_spec("legacy")

        self.assertIsInstance(spec, ToolSpec)
        self.assertEqual(spec.name, "legacy")
        self.assertEqual(spec.description, "A legacy tool.")
        self.assertEqual(spec.parameters["required"], ["query"])

    def test_unknown_tool_has_no_spec(self):
        self.assertIsNone(self.registry.get_spec("missing"))

    def test_registration_and_existing_lookup_contract_are_preserved(self):
        self.assertIs(self.registry.get("example"), self.example)
        self.assertEqual(self.registry.list_tools(), ["example"])
        self.assertEqual(list(self.registry.all()), [self.example])


if __name__ == "__main__":
    unittest.main()
