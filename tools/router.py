"""
NEXUS Tool Router

Preserves NEXUS's explicit routing priorities while sending registered tool
execution through the shared ToolExecutor policy boundary.
"""

import contextlib

from tools.calculator import CalculatorTool
from tools.conversion import solve
from tools.executor import ToolExecutor
from ui.status import activity


class ToolResult:

    def __init__(self, success=False, message="", spoken=None, handled=None, data=None):
        self.success = success
        self.message = message
        self.spoken = spoken
        self.handled = success if handled is None else handled
        self.data = data or {}


class ToolRouter:

    def __init__(self, registry, executor=None):
        self.registry = registry
        self.calculator = CalculatorTool()
        self._owns_executor = executor is None
        self.executor = executor or ToolExecutor(registry)

    def _execute_registered(self, tool, text):
        """Execute a registered tool through the shared policy boundary."""
        response = self.executor.execute(tool.name, query=text)
        data = getattr(response, "data", None) or {}
        spoken = data.get("spoken") if isinstance(data, dict) else None
        return ToolResult(
            bool(getattr(response, "success", False)),
            str(getattr(response, "message", "") or ""),
            spoken,
            handled=True,
            data=data
        )

    def execute_named(self, tool_name, arguments, match_query="", quiet=False):
        """Execute one explicitly selected registered tool after its own matcher approves."""
        tool = self.registry.get(tool_name)
        if tool is None:
            return ToolResult(False, f"Unknown tool: {tool_name}", handled=True)
        query = str(match_query or "")
        # Structured arguments are validated against the tool's schema by the
        # executor; the natural-language matcher only guards legacy commands.
        spec = self.registry.get_spec(tool_name)
        structured = bool(
            spec and spec.metadata.get("structured")
            and isinstance(arguments, dict) and set(arguments) - {"query"}
        )
        try:
            if not structured and not tool.can_handle(query):
                return ToolResult(
                    False,
                    f"Tool {tool_name!r} rejected the request during validation.",
                    handled=True
                )
        except Exception as error:
            return ToolResult(
                False,
                f"Tool {tool_name!r} could not validate the request: {error}",
                handled=True
            )

        category = str(getattr(tool, "category", "") or "").lower()
        label = (
            "Researching" if tool_name == "research" or category == "research"
            else "Searching" if tool_name == "browser"
            else "Opening application" if tool_name == "application"
            else "Working"
        )
        with (contextlib.nullcontext() if quiet else activity(label)):
            response = self.executor.execute(tool_name, arguments)
        data = getattr(response, "data", None) or {}
        spoken = data.get("spoken") if isinstance(data, dict) else None
        return ToolResult(
            bool(getattr(response, "success", False)),
            str(getattr(response, "message", "") or ""),
            spoken,
            handled=True,
            data=data
        )

    def execute(self, text):
        if not text:
            return ToolResult()

        query = text.lower().strip()

        # Whole sums and unit conversions never need a model.
        solved = solve(text)
        if solved:
            message, facts = solved
            return ToolResult(True, message, data={"facts": facts})

        # Keep calculator as the dedicated fast path.
        if self.calculator.can_handle(text):
            with activity("Calculating"):
                result = self.calculator.execute(text)
            if result is not None:
                return ToolResult(True, str(result))

        # Preserve browser-first routing.
        browser_tool = self.registry.get("browser")
        browser_commands = [
            "open browser", "launch browser", "start browser",
            "open website", "open youtube", "open google", "open github",
            "open wikipedia", "open reddit", "open chatgpt",
            "open instagram", "open whatsapp web", "go to", "visit",
            "browse", "search", "google"
        ]
        is_browser_command = any(command in query for command in browser_commands)

        if browser_tool and is_browser_command and browser_tool.can_handle(text):
            label = (
                "Searching"
                if any(word in query for word in ("search", "google"))
                else "Opening website"
            )
            with activity(label):
                return self._execute_registered(browser_tool, text)

        # Preserve application-control priority after browser commands.
        application_tool = self.registry.get("application")
        if application_tool and application_tool.can_handle(text):
            with activity("Opening application"):
                return self._execute_registered(application_tool, text)

        # Remaining tools retain registry order and can_handle selection.
        for tool in self.registry.all():
            if tool.name in ("browser", "application", "agent_calculator"):
                continue
            if tool.can_handle(text):
                with activity(
                    "Researching" if tool.name == "research" else "Working"
                ):
                    return self._execute_registered(tool, text)

        return ToolResult()

    def close(self, wait=False):
        """Close the executor only when this router created it."""
        if self._owns_executor:
            self.executor.close(wait=wait)
