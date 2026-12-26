"""Centralized NEXUS tool execution with validation and policy checks."""
import concurrent.futures
import inspect
import logging
import math
from threading import Lock

from tools.response import ToolResponse

logger = logging.getLogger(__name__)

class ToolExecutor:
    """Execute registered tools through one policy and error boundary."""

    def __init__(self, registry, max_workers=4, default_timeout=30.0):
        self.registry = registry
        self.default_timeout = max(0.1, float(default_timeout))
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)), thread_name_prefix="nexus-tool"
        )
        self._closed = False
        self._lock = Lock()

    def execute(self, tool_name, arguments=None, *, query=None,
                granted_capabilities=None, approve=None):
        """Run a tool by name with a mapping of arguments or legacy query."""
        with self._lock:
            if self._closed:
                return ToolResponse.failure("Tool executor is closed.")

        tool = self.registry.get(tool_name)
        if tool is None:
            return ToolResponse.failure(f"Unknown tool: {tool_name}")
        spec = self.registry.get_spec(tool_name)
        if spec is None:
            return ToolResponse.failure(f"Tool specification unavailable: {tool_name}")

        try:
            payload = self._prepare_arguments(arguments, query)
        except TypeError as error:
            return ToolResponse.failure(str(error))
        error = self._validate_arguments(spec.parameters, payload)
        if error:
            return ToolResponse.failure(error)

        granted = {str(x).strip().lower() for x in (granted_capabilities or ())}
        required = {str(x).strip().lower() for x in spec.required_capabilities}
        missing = required - granted
        if missing:
            return ToolResponse.failure("Missing required tool capabilities: " + ", ".join(sorted(missing)))

        if spec.requires_confirmation:
            approved = approve is True
            if callable(approve):
                try:
                    approved = bool(approve(spec))
                except Exception:
                    logger.exception("Tool approval callback failed for %s", tool_name)
                    approved = False
            if not approved:
                return ToolResponse.failure(f"Approval required before running tool: {tool_name}")

        try:
            call = self._build_call(tool, payload)
        except (TypeError, ValueError) as error:
            return ToolResponse.failure(f"Invalid arguments for {tool_name}: {error}")

        try:
            timeout = float(spec.timeout_seconds or self.default_timeout)
        except (TypeError, ValueError):
            timeout = self.default_timeout
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = self.default_timeout

        with self._lock:
            if self._closed:
                return ToolResponse.failure("Tool executor is closed.")
            future = self._pool.submit(call)
        try:
            raw = future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            # Threads cannot be safely killed. Never retry an uncertain side effect.
            logger.warning("Tool %s exceeded %.2fs; it may still be running", tool_name, timeout)
            return ToolResponse.failure(
                f"Tool {tool_name!r} timed out after {timeout:g} seconds. Its operation may still be running; it will not be retried automatically."
            )
        except Exception as error:
            logger.exception("Tool %s raised during execution", tool_name)
            return ToolResponse.failure(f"Tool {tool_name!r} failed: {error}")
        return self._normalize_result(raw, tool_name)

    @staticmethod
    def _prepare_arguments(arguments, query):
        if arguments is None:
            return {"query": query} if query is not None else {}
        if isinstance(arguments, str):
            return {"query": arguments}
        if not isinstance(arguments, dict):
            raise TypeError("Tool arguments must be an object or query string.")
        return dict(arguments)

    @staticmethod
    def _validate_arguments(schema, arguments):
        if not isinstance(schema, dict) or schema.get("type", "object") != "object":
            return "Tool parameter schema must describe an object."
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            return "Tool parameter schema has invalid properties."
        required = schema.get("required", [])
        if not isinstance(required, list):
            return "Tool parameter schema has invalid required fields."
        missing = [key for key in required if key not in arguments]
        if missing:
            return "Missing required argument(s): " + ", ".join(map(str, missing))
        if schema.get("additionalProperties", True) is False:
            unknown = sorted(set(arguments) - set(properties))
            if unknown:
                return "Unexpected argument(s): " + ", ".join(unknown)
        for key, value in arguments.items():
            definition = properties.get(key)
            if not isinstance(definition, dict):
                continue
            expected = definition.get("type")
            valid = {
                "string": lambda v: isinstance(v, str),
                "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
                "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
                "boolean": lambda v: isinstance(v, bool),
                "object": lambda v: isinstance(v, dict),
                "array": lambda v: isinstance(v, list),
            }.get(expected)
            if valid and not valid(value):
                return f"Argument {key!r} must be a {expected}."
        return None

    @staticmethod
    def _build_call(tool, arguments):
        execute = getattr(tool, "execute", None)
        if not callable(execute):
            raise ValueError("Registered tool has no callable execute method.")
        signature = inspect.signature(execute)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
            return lambda: execute(**arguments)
        try:
            signature.bind(**arguments)
            return lambda: execute(**arguments)
        except TypeError:
            pass
        if set(arguments) == {"query"}:
            try:
                signature.bind(arguments["query"])
                return lambda: execute(arguments["query"])
            except TypeError:
                pass
        if len(signature.parameters) == 1:
            try:
                signature.bind(arguments)
                return lambda: execute(arguments)
            except TypeError:
                pass
        raise TypeError("arguments do not match the tool execute signature")

    @staticmethod
    def _normalize_result(result, tool_name):
        if result is None:
            return ToolResponse.failure(f"Tool {tool_name!r} returned no result.")
        if hasattr(result, "success") and hasattr(result, "message"):
            return ToolResponse(bool(result.success), str(result.message or ""), getattr(result, "data", None))
        if isinstance(result, str):
            return ToolResponse.success(result)
        if isinstance(result, dict):
            return ToolResponse.success(str(result.get("message", "Tool completed.")), result)
        return ToolResponse.success(str(result))

    def close(self, wait=False):
        """Stop accepting new calls and optionally wait for active calls."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._pool.shutdown(wait=bool(wait), cancel_futures=True)
