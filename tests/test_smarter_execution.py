"""
Routing, plan-once execution, task isolation and research accuracy.

Real router, executor, task store and agent loop; the model, web pages and
PC readings are faked. Figures and products are invented.
"""

import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from core.intent import IntentFastPath
from core.intent_runner import IntentRunner
from core.planner import Plan
from core.requirements import is_relevant, relevant_history
from research import ranking
from research.pipeline import ResearchPipeline
from tests import test_intelligence_core as core
from tests.test_intelligence_core import Reply, call, final
from tests.test_streaming import load_assistant_class
from tools.base import BaseTool
from tools.response import ToolResponse

YEAR = time.localtime().tm_year
JAPAN = {
    "id": 1, "topic": "population of Japan",
    "title": "Research brief: population of Japan",
    "content": "The population of Japan is the total usage and memory of "
               "figures you can calculate as a percentage.",
    "source_name": "NEXUS", "source_url": "https://example.jp",
    "verification_status": "unverified", "confidence": 0.0,
}


def plan(*steps):
    return {"decision": "plan", "steps": list(steps)}


def step(tool, after=None, **arguments):
    item = {"tool": tool, "arguments": arguments}
    if after:
        item["after"] = after
    return item


class Reader(BaseTool):
    """Read-only tool that can prove it overlapped with another."""

    category = "reading"
    metadata = {"read_only": True}

    def __init__(self, name, gate=None, fail_times=0):
        self.name = name
        self.description = f"Reads {name}."
        self.capabilities = (name,)
        self.gate = gate
        self.fail_times = fail_times
        self.calls = 0

    def can_handle(self, query):
        return True

    def execute(self, query):
        self.calls += 1
        if self.gate:
            self.gate.wait(timeout=5)   # breaks unless both run at once
        if self.calls <= self.fail_times:
            return ToolResponse.failure(f"{self.name} is busy")
        return f"{self.name} reading {self.calls}"


class NoPlanner:
    def plan(self, text, recent=None):
        raise AssertionError("planner should not be needed")


class NoAgent:
    def run(self, text, recent=None):
        raise AssertionError("agent should not be needed")


class Routing(core.Harness):
    def setUp(self):
        super().setUp()
        self.pc = core.PcInfo()
        self.registry.register(self.pc)

    def resolve(self, text, planner=None, agent=None):
        runner = IntentRunner(self.router, IntentFastPath(),
                              planner or NoPlanner(), lambda *a: "",
                              agent_loop=agent or NoAgent())
        with patch("core.agent_loop.requests.post",
                   side_effect=AssertionError("no model call expected")):
            return runner.resolve(text)

    def test_conversation_skips_planner_and_agent(self):
        for text in ("How are you today?", "What is RAM memory?",
                     "Why is the sky blue?", "Explain how a processor works"):
            with self.subTest(text=text):
                self.assertFalse(self.resolve(text).handled)

    def test_question_the_planner_calls_chat_gets_no_second_pass(self):
        class Chat:
            def plan(self, text, recent=None):
                return Plan(kind="chat")

        result = self.resolve("Can you help me think about my sleep?", Chat())
        self.assertFalse(result.handled)

    def test_calculation_runs_directly(self):
        self.assertIn("96", self.resolve("what is 12 * 8").message)

    def test_system_information_runs_directly(self):
        result = self.resolve("how much RAM do I have")
        self.assertIn("16 GB", result.message)

    def test_cpu_and_memory_are_both_read_without_the_planner(self):
        for text in ("check my CPU and RAM", "what is my CPU and RAM usage"):
            with self.subTest(text=text):
                self.pc.calls.clear()
                self.assertTrue(self.resolve(text).success)
                self.assertEqual(len(self.pc.calls), 2)

    def test_single_lookup_runs_research_without_the_agent(self):
        result = self.resolve("What is the latest widget count?")
        self.assertEqual(len(self.research.topics), 1)
        self.assertIn("https://example.org/w", result.message)


class PlanOnce(core.Harness):
    def add(self, *tools):
        for tool in tools:
            self.registry.register(tool)

    def test_independent_steps_run_together_with_two_model_calls(self):
        gate = threading.Barrier(2)
        self.add(Reader("alpha", gate), Reader("beta", gate))
        result = self.run_agent(
            "read alpha and beta",
            plan(step("alpha", query="a"), step("beta", query="b")),
            final("Both read."))
        self.assertTrue(result.success, result.message)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual([s for _, s in self.steps()], ["completed"] * 2)
        traces = self.tasks.get_agent_traces(self.tasks.list_tasks(1)[0]["task_id"])
        self.assertEqual({t["tool_name"] for t in traces}, {"alpha", "beta"})
        self.assertIn("alpha reading", self.sent[1][-2] + self.sent[1][-4])

    def test_dependent_steps_run_in_order(self):
        order = []
        first, second = Reader("alpha"), Reader("beta")
        for tool in (first, second):
            tool.execute = lambda query, name=tool.name: order.append(name) or name
        self.add(first, second)
        self.run_agent(
            "read alpha then beta",
            plan(step("beta", [2], query="b"), step("alpha", query="a")),
            final("Done."))
        self.assertEqual(order, ["alpha", "beta"])
        self.assertEqual(len(self.sent), 2)

    def test_failure_stops_dependants_and_replans(self):
        flaky, later = Reader("alpha", fail_times=1), Reader("beta")
        self.add(flaky, later)
        result = self.run_agent(
            "read alpha then beta",
            plan(step("alpha", query="a"), step("beta", [1], query="b")),
            plan(step("alpha", query="a again"), step("beta", [1], query="b")),
            final("Recovered."))
        self.assertEqual((flaky.calls, later.calls), (2, 1))
        self.assertIn("Part of the plan did not run", self.sent[1][-1])
        self.assertIn("alpha is busy", result.message)

    def test_a_guessed_value_for_a_later_step_is_not_run(self):
        result = self.run_agent(
            "Find the current widget count and calculate 25% of it",
            plan(step("research", topic="widget count"),
                 step("agent_calculator", [1], expression="5000*0.25")),
            plan(step("agent_calculator", expression="1200*0.25")),
            final("25% of 1,200 is 300."))
        self.assertTrue(result.success, result.message)
        self.assertEqual(self.steps(), [("tool:research", "completed"),
                                        ("tool:agent_calculator", "completed")])
        self.assertNotIn("1250", result.message)

    def test_stated_figure_is_calculated_with_no_planning_call(self):
        def research(topic, research_question=None):
            return ToolResponse.success("Research results: 124.39 million", {
                "sources": [{"url": "https://stats.gov.fd/p", "title": "Stats"}],
                "findings": [{"kind": "figure", "value": "124.39 million",
                              "amount": 124390000.0, "year": YEAR,
                              "projection": False}],
                "stated": "- 124.39 million"})

        self.research.research_topic = research
        result = self.run_agent(
            "Find the current population of Freedonia and calculate 10% of it")
        self.assertTrue(result.success, result.message)
        self.assertEqual(self.sent, [])
        self.assertIn("= 12439000", result.message)


class ReviewFindings(core.Harness):
    def test_shortcut_never_drops_a_further_action(self):
        def research(topic, research_question=None):
            return ToolResponse.success("124.39 million", {"findings": [
                {"kind": "figure", "value": "124.39 million",
                 "amount": 124390000.0, "year": YEAR, "projection": False}]})

        self.research.research_topic = research
        self.run_agent(
            "Find the current population of Freedonia and calculate 10% of it "
            "and save a note saying done",
            call("notes", query="note done"), final("Saved."))
        self.assertEqual(len(self.notes.calls), 1)

    def test_unreadable_plan_is_corrected_not_dropped(self):
        result = self.run_agent(
            "note one thing", plan({"tool": "notes"}, step("notes", ["x"])),
            plan(step("notes", query="note one")), final("Noted."))
        self.assertTrue(result.success, result.message)
        self.assertEqual(len(self.notes.calls), 1)

    def test_a_second_action_is_not_a_single_lookup(self):
        runner = IntentRunner(self.router, IntentFastPath(), NoPlanner(),
                              lambda *a: "")
        check = lambda text: runner._is_single_lookup(text, [])
        self.assertFalse(check(
            "What is the latest widget count and then take a screenshot"))
        self.assertTrue(check(
            "What is the latest widget count and provide your sources"))
        self.assertTrue(check(
            "What is the latest version of Gadget and when was it released?"))

    def test_years_and_second_questions_are_not_direct_facts(self):
        for text in ("What was the population of Freedonia in 1950?",
                     "What is the population of Freedonia and who is its president?"):
            self.assertFalse(ranking.is_fact_lookup(text), text)

    def test_prose_is_not_a_unit_and_compound_numbers_are_whole(self):
        topic = "current population of Freedonia"
        for text, amount in (
            ("The population of Freedonia, spread in thousands of villages, "
             f"was 8,500,000 in {YEAR}.", 8_500_000),
            (f"The population of Freedonia was 1\u51042439\u4e07 in {YEAR}.",
             124_390_000),
        ):
            found = ranking.findings(topic, topic, [page("https://a.gov.fd", text)])
            self.assertAlmostEqual(found[0]["amount"], amount)

    def test_follow_ups_and_percent_questions_keep_context(self):
        earlier = [{"role": "user", "content": "Japan's economy"},
                   {"role": "assistant", "content": "Japan has a large economy."}]
        for text in ("What is Japan's GDP?", "how many people live there?",
                     "tell me more"):
            self.assertEqual(relevant_history(text, earlier), earlier, text)
        self.assertTrue(is_relevant(
            "what percent of Japan's population is over 65", JAPAN["title"]))


class Isolation(core.Harness):
    CPU = "What is my CPU usage and RAM, and what percentage is 8 out of 32?"

    def assistant(self):
        cls = load_assistant_class()
        item = cls.__new__(cls)
        item.knowledge = MagicMock()
        item.knowledge.search.return_value = [dict(JAPAN)]
        item.research_tool = MagicMock()
        item.research_tool.research_pipeline.retrieve_context.return_value = None
        return item

    def test_stored_japan_research_stays_out_of_pc_requests(self):
        for text in (self.CPU, "show my memory usage and calculate 20% of 16"):
            with self.subTest(text=text):
                self.assertIsNone(self.assistant().get_relevant_knowledge(text))

    def test_stored_research_is_still_used_for_its_own_subject(self):
        found = self.assistant().get_relevant_knowledge(
            "Remind me about the population of Japan")
        self.assertIn("population of Japan", found)

    def test_research_index_ignores_filler_word_matches(self):
        pipeline = ResearchPipeline(
            MagicMock(), os.path.join(self.folder.name, "r.db"))
        try:
            session = pipeline.store.create_session("japan", "japan", "adaptive")
            pipeline.store.save_source(session, {
                "title": "Population of Japan", "url": "https://example.jp/p",
                "content": "The population of Japan and the figures for it.",
                "relevance_score": 1.0})
            self.assertIsNone(pipeline.retrieve_context(
                "what is the status of the printer and the scanner"))
            self.assertIsNotNone(pipeline.retrieve_context("Japan population"))
        finally:
            pipeline.close()

    def test_japan_history_never_reaches_a_later_pc_task(self):
        self.registry.register(core.PcInfo())
        earlier = [
            {"role": "user", "content": "What is the population of Japan?"},
            {"role": "assistant", "content": "Japan has 124.39 million people."},
        ]
        sent = []

        def post(url, json=None, timeout=None):
            sent.append(str(json["messages"][1:]))
            return Reply(plan(step("system", query="cpu usage"),
                              step("agent_calculator", expression="8/32*100"))
                         if len(sent) == 1 else final("8 of 32 is 25%."))

        with patch("core.agent_loop.requests.post", side_effect=post):
            result = self.agent.run(self.CPU, earlier)
        self.assertNotIn("Japan", "".join(sent) + result.message)
        self.assertEqual(len(sent), 2)

    def test_follow_ups_keep_their_history(self):
        earlier = [{"role": "user", "content": "population of Japan"},
                   {"role": "assistant", "content": "124.39 million."}]
        self.assertEqual(relevant_history("calculate 10% of that", earlier), earlier)
        self.assertEqual(relevant_history("how did Japan change?", earlier), earlier)
        self.assertEqual(relevant_history("check my CPU", earlier), [])
        self.assertFalse(is_relevant("what percentage of RAM is used",
                                     JAPAN["title"], JAPAN["content"]))

    def test_each_run_starts_with_no_observations(self):
        first = self.run_agent("find the latest widget count and note it",
                               call("research", topic="widget count"),
                               call("notes", query="note the widget count"),
                               final("Noted."))
        self.assertIn("https://example.org/w", first.message)
        second = self.run_agent("note that the printer is fixed",
                                call("notes", query="note printer fixed"),
                                final("Noted."))
        self.assertNotIn("https://example.org/w", second.message)
        self.assertNotIn("widget", second.message)


def page(url, text, title="Page"):
    return {"url": url, "title": title, "content": text, "published_at": ""}


class Accuracy(unittest.TestCase):
    TOPIC = "current population of Freedonia"

    def figures(self, *pages):
        return ranking.findings(self.TOPIC, self.TOPIC, list(pages))

    def versions(self, *pages):
        topic = "latest version of Python"
        return ranking.findings(topic, topic, list(pages))

    def test_unreleased_version_does_not_beat_the_official_release(self):
        official = page("https://www.python.org/downloads",
                        "Latest: Python 3.15.3 is ready.")
        for text in ("Python 3.16 is in development.",
                     "What's new in Python 3.16 for developers.",
                     "Python 3.16.0 final: October 5, %d." % (YEAR + 1),
                     "Python 3.16 has a new garbage collector."):
            with self.subTest(text=text):
                found = self.versions(page("https://docs.python.org/3/x", text),
                                      official)
                self.assertEqual(found[0]["value"], "3.15.3")

    def test_scales_and_units_are_kept(self):
        for written in ("124.39 million", "124,390 thousand",
                        "12,439 ten thousand", "12,439\u4e07", "124,390,000"):
            with self.subTest(written=written):
                found = self.figures(page(
                    "https://stats.gov.fd/p",
                    f"The population of Freedonia was {written} in {YEAR}."))
                self.assertAlmostEqual(found[0]["amount"], 124_390_000)
        header = self.figures(page(
            "https://stats.gov.fd/p",
            f"The population of Freedonia (thousands) was 124,390 in {YEAR}."))
        self.assertAlmostEqual(header[0]["amount"], 124_390_000)

    def test_a_power_of_ten_conflict_is_flagged_not_preferred(self):
        found = self.figures(
            page("https://blog.example.com/a",
                 f"The population of Freedonia was 12.439 million in {YEAR}."),
            page("https://stats.gov.fd/p",
                 f"The population of Freedonia was 124.39 million in {YEAR}."))
        self.assertEqual(found[0]["value"], "124.39 million")
        self.assertTrue(ranking.conflicting(found))
        self.assertIn("unit error", ranking.describe(found))

    def test_projections_are_left_out_when_actual_figures_exist(self):
        found = self.figures(
            page("https://a.example.com/x",
                 "The population of Freedonia is projected to be 3 million by 2060."),
            page("https://b.example.com/x",
                 "The population of Freedonia is forecast to be 2 million."),
            page("https://stats.gov.fd/p",
                 f"The population of Freedonia was estimated at 4 million in {YEAR}."))
        self.assertEqual([f["basis"] for f in found], ["estimate"])

    def pipeline(self, topic, pages, reply="unused"):
        llm = MagicMock()
        llm.generate_response.return_value = reply
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        item = ResearchPipeline(llm, os.path.join(folder.name, "r.db"))
        self.addCleanup(item.close)
        filler = " ".join(f"Sentence {n} gives more background on {topic}."
                          for n in range(15))
        for entry in pages:
            entry["content"] += " " + filler
        return llm, item.analyse_and_store(topic, topic, pages)[0]

    def test_a_stated_fact_needs_no_model_call(self):
        llm, summary = self.pipeline(self.TOPIC, [page(
            "https://stats.gov.fd/p",
            f"The population of Freedonia was 4.2 million in {YEAR}.",
            "Population of Freedonia")])
        llm.generate_response.assert_not_called()
        self.assertIn("4.2 million", summary)

    def test_brief_cannot_claim_verification_or_new_figures(self):
        _, summary = self.pipeline(
            "solar panels",
            [page("https://a.example.com/x", "Solar panels reach 22 percent.",
                  "Solar panels")],
            "This is verified: solar panels reach 93 percent.")
        self.assertIn("nothing here has been verified", summary)
        self.assertIn("not found in the sources", summary)
        self.assertIn("93", summary.split("unconfirmed")[1])


if __name__ == "__main__":
    unittest.main()
