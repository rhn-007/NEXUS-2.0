import unittest
from types import SimpleNamespace

from core.intent_runner import IntentRunner
from tools.router import ToolResult


class FakeRouter:
    registry = None

    def execute(self, text):
        return ToolResult(False, "", handled=False)


class FakeFastPath:
    def fast_steps(self, text):
        return []

    def looks_like_request(self, text):
        return True


class FakePlanner:
    def plan(self, text, recent=None):
        return SimpleNamespace(
            kind="chat",
            valid=True,
            planner_ms=1.0,
            steps=[],
            expects="",
        )


class FakeAgent:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def run(self, text, recent=None):
        self.requests.append((text, recent))
        return self.result


class AgentIntentIntegrationTests(unittest.TestCase):
    def make_runner(self, agent):
        return IntentRunner(
            router=FakeRouter(),
            fast=FakeFastPath(),
            planner=FakePlanner(),
            run_builtin=lambda action, value: "",
            agent_loop=agent,
        )

    def test_agent_is_fallback_after_fixed_planner_declines_action(self):
        agent = FakeAgent(ToolResult(True, "Agent completed.", handled=True))
        runner = self.make_runner(agent)
        result = runner.resolve("please handle this request", [{"role": "user", "content": "context"}])

        self.assertTrue(result.success)
        self.assertEqual(result.message, "Agent completed.")
        self.assertEqual(len(agent.requests), 1)

    def test_unhandled_agent_result_falls_back_to_conversation(self):
        agent = FakeAgent(None)
        runner = self.make_runner(agent)
        result = runner.resolve("please handle this request")

        self.assertFalse(result.success)
        self.assertFalse(result.handled)
        self.assertEqual(len(agent.requests), 1)


if __name__ == "__main__":
    unittest.main()
