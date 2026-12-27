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
        """Return a ToolSpec, preserving metadata on legacy tool classes."""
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

        # Legacy tools may not inherit BaseTool, but class-level policy and
        # timeout attributes must still be honored by the central executor.
        parameters = getattr(tool, "parameters", None)
        if parameters is None:
            parameters = ToolSpec.__dataclass_fields__["parameters"].default_factory()
        return ToolSpec(
            name=str(getattr(tool, "name", name)),
            description=str(getattr(tool, "description", "")),
            parameters=parameters,
            category=str(getattr(tool, "category", "") or ""),
            requires_confirmation=bool(getattr(tool, "requires_confirmation", False)),
            timeout_seconds=float(getattr(tool, "timeout_seconds", 30.0) or 30.0),
            capabilities=list(getattr(tool, "capabilities", ()) or ()),
            required_capabilities=list(getattr(tool, "required_capabilities", ()) or ()),
            cost_estimate=float(getattr(tool, "cost_estimate", 0.0) or 0.0),
            latency_estimate=float(getattr(tool, "latency_estimate", 0.0) or 0.0),
            metadata=dict(getattr(tool, "metadata", {}) or {}),
        )

    def describe_tools(self, capabilities=None):
        """Return JSON-serializable descriptions, optionally capability-filtered."""
        requested = {
            str(item).strip().lower()
            for item in (capabilities or ())
            if str(item).strip()
        }
        descriptions = []
        for name in self.tools:
            spec = self.get_spec(name)
            if spec is None:
                continue
            available = {
                str(item).strip().lower()
                for item in spec.capabilities
                if str(item).strip()
            }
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
                "cost_estimate": spec.cost_estimate,
                "latency_estimate": spec.latency_estimate,
                "metadata": dict(spec.metadata),
            })
        return descriptions

    def find_by_capability(self, capability):
        """Return registered tools advertising the requested capability."""
        capability = str(capability or "").strip().lower()
        if not capability:
            return []
        matches = []
        for name, tool in self.tools.items():
            spec = self.get_spec(name)
            if spec and capability in {str(item).lower() for item in spec.capabilities}:
                matches.append(tool)
        return matches

    def to_openai_functions(self, capabilities=None):
        """Return function-calling descriptions for compatible tools."""
        return [{
            "type": "function",
            "function": {
                "name": item["name"],
                "description": item["description"],
                "parameters": item["parameters"],
            },
        } for item in self.describe_tools(capabilities=capabilities)]