"""Tests for Qwen native tool-call integration in the NEXUS agent loop."""

import json
import unittest
from unittest.mock import patch

from core.agent_loop import AgentLoop
from tools.base import BaseTool
from tools.registry import ToolRegistry
from tools.router import ToolRouter


class NativeTool(BaseTool):
    name = "native_echo"
    description = "Echo a supplied message."
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    }

    def can_handle(self, query):
        return bool(query)

    def execute(self, query):
        return query


class FakeResponse:
    ok = True

    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


class QwenNativeToolCallTests(unittest.TestCase):
    def setUp(self):
        registry = ToolRegistry()
        registry.register(NativeTool())
        self.router = ToolRouter(registry)
        self.agent = AgentLoop(
            self.router, "http://localhost:11434/api/chat", "qwen3.5:4b"
        )

    def tearDown(self):
        self.router.close(wait=True)

    def test_native_tool_call_is_converted_to_validated_agent_decision(self):
        response = FakeResponse({
            "message": {
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "native_echo",
                        "arguments": {"query": "hello"},
                    }
                }],
            }
        })
        with patch("core.agent_loop.requests.post", return_value=response) as post:
            decision = self.agent._ask_model([
                {"role": "system", "content": "test"}
            ])

        self.assertEqual(decision, {
            "decision": "tool",
            "tool": "native_echo",
            "arguments": {"query": "hello"},
        })
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["tools"][0]["function"]["name"], "native_echo")
        self.assertEqual(payload["model"], "qwen3.5:4b")

    def test_native_tool_arguments_may_be_json_text(self):
        response = FakeResponse({
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "native_echo",
                        "arguments": '{"query":"hello"}',
                    }
                }]
            }
        })
        with patch("core.agent_loop.requests.post", return_value=response):
            decision = self.agent._ask_model([])
        self.assertEqual(decision["arguments"], {"query": "hello"})

    def test_json_decision_fallback_remains_supported(self):
        response = FakeResponse({
            "message": {
                "content": json.dumps({
                    "decision": "final",
                    "message": "Completed from observations.",
                })
            }
        })
        with patch("core.agent_loop.requests.post", return_value=response):
            decision = self.agent._ask_model([])
        self.assertEqual(decision["decision"], "final")

    def test_invalid_native_arguments_are_rejected(self):
        response = FakeResponse({
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "native_echo",
                        "arguments": ["not", "an", "object"],
                    }
                }]
            }
        })
        with patch("core.agent_loop.requests.post", return_value=response):
            with self.assertRaises(ValueError):
                self.agent._ask_model([])


if __name__ == "__main__":
    unittest.main()
