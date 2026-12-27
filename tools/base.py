"""
NEXUS Tool Base

Every tool in NEXUS follows this interface. ToolSpec mirrors the
declarative contract used by OpenJarvis while retaining NEXUS's
legacy can_handle(query) and execute(query) methods.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolSpec:
    """Declarative description of a tool's interface and characteristics."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    })
    category: str = ""
    cost_estimate: float = 0.0
    latency_estimate: float = 0.0
    requires_confirmation: bool = False
    timeout_seconds: float = 30.0
    capabilities: list[str] = field(default_factory=list)
    required_capabilities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class BaseTool(ABC):
    """Base class for all NEXUS tools.

    The default spec keeps existing tools compatible. New tools may override
    spec or declare the corresponding class attributes to expose richer,
    machine-readable metadata to the planner and executor.
    """

    name = "base"
    description = "Generic NEXUS tool"
    category = ""
    parameters = None
    capabilities = ()
    required_capabilities = ()
    requires_confirmation = False
    timeout_seconds = 30.0
    cost_estimate = 0.0
    latency_estimate = 0.0
    metadata = {}

    @property
    def spec(self) -> ToolSpec:
        """Return the declarative tool specification."""

        parameters = self.parameters
        if parameters is None:
            parameters = ToolSpec.__dataclass_fields__["parameters"].default_factory()

        return ToolSpec(
            name=str(self.name),
            description=str(self.description),
            parameters=parameters,
            category=str(self.category or ""),
            requires_confirmation=bool(self.requires_confirmation),
            timeout_seconds=float(self.timeout_seconds),
            capabilities=list(self.capabilities or ()),
            required_capabilities=list(self.required_capabilities or ()),
            cost_estimate=float(self.cost_estimate or 0.0),
            latency_estimate=float(self.latency_estimate or 0.0),
            metadata=dict(self.metadata or {}),
        )

    def verify(self, arguments, response):
        """Optionally verify a postcondition; return None when unsupported.

        Override this in tools that can independently inspect the resulting
        state. Return a boolean or a mapping with 'verified' and 'evidence'.
        """
        return None

    @abstractmethod
    def can_handle(self, query: str) -> bool:
        """Determine whether this tool can handle a natural-language request."""

        raise NotImplementedError

    @abstractmethod
    def execute(self, query: str):
        """Execute the legacy NEXUS natural-language command."""

        raise NotImplementedError

    def info(self):
        return {
            "name": self.name,
            "description": self.description,
        }

    def to_openai_function(self) -> dict[str, Any]:
        """Convert this tool's specification to function-calling format."""

        spec = self.spec
        return {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
            },
        }
