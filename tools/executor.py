"""Centralized NEXUS tool execution with validation and policy checks."""
import concurrent.futures
import inspect
import json
import logging
import math
import re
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
                return self._failure("Tool executor is closed.", "unavailable")

        tool = self.registry.get(tool_name)
        if tool is None:
            return self._failure(f"Unknown tool: {tool_name}", "unknown_tool")
        spec = self.registry.get_spec(tool_name)
        if spec is None:
            return self._failure(f"Tool specification unavailable: {tool_name}", "invalid_arguments")

        try:
            payload = self._prepare_arguments(arguments, query)
        except TypeError as error:
            return self._failure(str(error), "invalid_arguments")
        if self._contains_non_finite_number(payload):
            return self._failure(
                "Tool arguments must contain only finite numbers.",
                "invalid_arguments")
        try:
            encoded_payload = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError):
            return self._failure("Tool arguments must contain only valid JSON-compatible values.", "invalid_arguments")
        if len(encoded_payload) > 16 * 1024:
            return self._failure("Tool arguments exceed the 16 KB safety limit.", "invalid_arguments")

        try:
            error = self._validate_arguments(spec.parameters, payload)
        except Exception as validation_error:
            logger.exception("Tool schema validation failed for %s", tool_name)
            return self._failure(
                f"Tool {tool_name!r} has an invalid argument schema: {validation_error}",
                "invalid_arguments")
        if error:
            return self._failure(error, "invalid_arguments")

        granted = {str(x).strip().lower() for x in (granted_capabilities or ())}
        required = {str(x).strip().lower() for x in spec.required_capabilities}
        missing = required - granted
        if missing:
            return self._failure("Missing required tool capabilities: " + ", ".join(sorted(missing)), "permission")

        if spec.requires_confirmation:
            approved = approve is True
            if callable(approve):
                try:
                    approved = bool(approve(spec))
                except Exception:
                    logger.exception("Tool approval callback failed for %s", tool_name)
                    approved = False
            if not approved:
                return self._failure(f"Approval required before running tool: {tool_name}", "permission")

        try:
            call = self._build_call(tool, payload)
        except (TypeError, ValueError) as error:
            return self._failure(f"Invalid arguments for {tool_name}: {error}", "invalid_arguments")

        try:
            timeout = float(spec.timeout_seconds or self.default_timeout)
        except (TypeError, ValueError):
            timeout = self.default_timeout
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = self.default_timeout

        with self._lock:
            if self._closed:
                return self._failure("Tool executor is closed.", "unavailable")
            future = self._pool.submit(call)
        try:
            raw = future.result(timeout=timeout)
        except concurrent.futures.TimeoutError as error:
            # A tool may itself raise TimeoutError, or it may finish just as
            # the wait expires. Inspect a completed future before classifying it.
            if future.done():
                try:
                    raw = future.result()
                except Exception as tool_error:
                    logger.exception("Tool %s raised after dispatch", tool_name)
                    if isinstance(tool_error, TimeoutError):
                        return ToolResponse.failure(
                            f"Tool {tool_name!r} raised a timeout: {tool_error}"
                        )
                    return ToolResponse.failure(
                        f"Tool {tool_name!r} failed: {tool_error}"
                    )
                return self._normalize_result(raw, tool_name)
            # Threads cannot be safely killed. Never retry an uncertain side effect.
            logger.warning("Tool %s exceeded %.2fs; it may still be running", tool_name, timeout)
            return self._failure(
                f"Tool {tool_name!r} timed out after {timeout:g} seconds. Its operation may still be running; it will not be retried automatically.",
                "timeout")
        except Exception as error:
            logger.exception("Tool %s raised during execution", tool_name)
            return ToolResponse.failure(f"Tool {tool_name!r} failed: {error}")
        return self._normalize_result(raw, tool_name)

    @staticmethod
    def _failure(message, error_type):
        return ToolResponse.failure(message, {"error_type": error_type})

    @staticmethod
    def _contains_non_finite_number(value):
        """Find NaN or infinity recursively before JSON serialization."""
        if isinstance(value, float):
            return not math.isfinite(value)
        if isinstance(value, dict):
            return any(
                ToolExecutor._contains_non_finite_number(item)
                for item in value.values()
            )
        if isinstance(value, (list, tuple)):
            return any(
                ToolExecutor._contains_non_finite_number(item)
                for item in value
            )
        return False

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
        return ToolExecutor._validate_value("arguments", arguments, schema)

    @staticmethod
    def _validate_value(name, value, definition):
        """Validate the JSON Schema subset used by registered NEXUS tools."""
        if not isinstance(definition, dict):
            return f"Schema for {name!r} must be an object."

        expected = definition.get("type")
        if isinstance(expected, list):
            type_valid = any(
                ToolExecutor._matches_type(value, item)
                for item in expected
            )
        else:
            type_valid = (
                expected is None
                or ToolExecutor._matches_type(value, expected)
            )
        if not type_valid:
            return f"Argument {name!r} must be a {expected}."

        if "enum" in definition and value not in definition["enum"]:
            return f"Argument {name!r} must be one of the allowed values."
        if "const" in definition and value != definition["const"]:
            return f"Argument {name!r} must equal the required value."

        if isinstance(value, str):
            if len(value) < int(definition.get("minLength", 0)):
                return f"Argument {name!r} is shorter than the minimum length."
            if "maxLength" in definition and len(value) > int(definition["maxLength"]):
                return f"Argument {name!r} exceeds the maximum length."
            pattern = definition.get("pattern")
            if pattern:
                try:
                    if re.search(str(pattern), value) is None:
                        return f"Argument {name!r} does not match the required pattern."
                except re.error:
                    return f"Schema for {name!r} contains an invalid pattern."

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not math.isfinite(value):
                return f"Argument {name!r} must be a finite number."
            if "minimum" in definition and value < definition["minimum"]:
                return f"Argument {name!r} is below the minimum value."
            if "maximum" in definition and value > definition["maximum"]:
                return f"Argument {name!r} exceeds the maximum value."

        if isinstance(value, list):
            if len(value) < int(definition.get("minItems", 0)):
                return f"Argument {name!r} has too few items."
            if "maxItems" in definition and len(value) > int(definition["maxItems"]):
                return f"Argument {name!r} has too many items."
            item_schema = definition.get("items")
            if isinstance(item_schema, dict):
                for index, item in enumerate(value):
                    error = ToolExecutor._validate_value(
                        f"{name}[{index}]", item, item_schema
                    )
                    if error:
                        return error

        if isinstance(value, dict):
            properties = definition.get("properties", {})
            if not isinstance(properties, dict):
                return f"Schema for {name!r} has invalid properties."
            required = definition.get("required", [])
            if not isinstance(required, list):
                return f"Schema for {name!r} has invalid required fields."
            missing = [key for key in required if key not in value]
            if missing:
                return (
                    f"Missing required argument(s) in {name}: "
                    + ", ".join(map(str, missing))
                )
            additional = definition.get("additionalProperties", True)
            if additional is False:
                unknown = sorted(set(value) - set(properties))
                if unknown:
                    return f"Unexpected argument(s) in {name}: " + ", ".join(unknown)
            for key, item in value.items():
                child_schema = properties.get(key)
                if isinstance(child_schema, dict):
                    error = ToolExecutor._validate_value(
                        f"{name}.{key}", item, child_schema
                    )
                    if error:
                        return error
                elif isinstance(additional, dict):
                    error = ToolExecutor._validate_value(
                        f"{name}.{key}", item, additional
                    )
                    if error:
                        return error
        return None

    @staticmethod
    def _matches_type(value, expected):
        return {
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "null": lambda v: v is None,
        }.get(expected, lambda v: False)(value)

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
