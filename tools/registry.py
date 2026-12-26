"""
NEXUS Tool Registry

Stores tools and exposes their declarative specifications for runtime
discovery, capability-based selection and model tool descriptions.
"""

import logging

from tools.base import ToolSpec


logger = logging.getLogger(__name__)


class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def register(self, tool):
        if not tool:
            return

        name = getattr(tool, "name", None)
        if not name:
            logger.warning("Tool missing name.")
            return

        self.tools[name] = tool
        logger.info("Registered tool: %s", name)

    def get(self, name):
        return self.tools.get(name)

    def list_tools(self):
        return list(self.tools.keys())

    def all(self):
        return self.tools.values()

    def get_spec(self, name):
        """Return a ToolSpec, including a legacy-compatible fallback."""

        tool = self.get(name)
        if tool is None:
            return None

        try:
            spec = getattr(tool, "spec", None)
        except Exception as error:
            logger.warning("Could not read spec for tool %s: %s", name, error)
            spec = None

        if isinstance(spec, ToolSpec):
            return spec

        # Some older tools (for example CalculatorTool) do not inherit
        # BaseTool. Keep them discoverable without requiring an immediate
        # migration of their public interface.
        return ToolSpec(
            name=str(getattr(tool, "name", name)),
            description=str(getattr(tool, "description", "")),
        )

    def describe_tools(self, capabilities=None):
        """Return JSON-serializable tool descriptions for planner/agent use.

        When capabilities are supplied, only tools advertising at least one
        matching capability are returned. An empty/None filter returns all.
        """

        requested = set(capabilities or ())
        descriptions = []

        for name, tool in self.tools.items():
            spec = self.get_spec(name)
            if spec is None:
                continue

            available = set(spec.capabilities)
            if requested and not requested.intersection(available):
                continue

            descriptions.append({
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
                "category": spec.category,
                "capabilities": list(spec.capabilities),
                "required_capabilities": list(spec.required_capabilities),
                "requires_confirmation": spec.requires_confirmation,
                "timeout_seconds": spec.timeout_seconds,
                "metadata": dict(spec.metadata),
            })

        return descriptions

    def find_by_capability(self, capability):
        """Return registered tools that advertise the requested capability."""

        capability = str(capability or "").strip().lower()
        if not capability:
            return []

        matches = []
        for name, tool in self.tools.items():
            spec = self.get_spec(name)
            if spec and capability in {
                str(item).lower() for item in spec.capabilities
            }:
                matches.append(tool)

        return matches

    def to_openai_functions(self, capabilities=None):
        """Return function-calling descriptions for compatible tools."""

        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["parameters"],
                },
            }
            for item in self.describe_tools(capabilities=capabilities)
        ]
