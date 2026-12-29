"""
Stopping once the work is done, and what research reports as stated.

The real agent loop, router and research tool run; only the model and the
web pages are faked. Subjects are invented so nothing depends on real facts.
"""

import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import requests

from research import ranking
from research.pipeline import ResearchPipeline
from tools.research import ResearchTool
from tests import test_intelligence_core as core
from tools.calculator import AgentCalculatorTool
from tools.registry import ToolRegistry
from tools.router import ToolRouter
from core.agent_loop import AgentLoop
from tests.test_intelligence_core import ask, call, final

YEAR = time.localtime().tm_year
FILLER = " ".join(
    f"Paragraph {n} describes background material about the topic in plain words."
    for n in range(12)
)


def page(url, text, title="Gadgetlang latest version"):
    return {"url": url, "title": title, "publisher": url.split("/")[2],
            "content": text + " " + FILLER, "published_at": ""}


class StopsWhenDone(core.Harness):
    MIXED = core.Clarification.MIXED
    NoPlanner = core.Clarification.NoPlanner
    resolve = core.Clarification.resolve

    def setUp(self):
        super().setUp()
        self.pc = core.PcInfo()
        self.registry.register(self.pc)

    DONE = [call("system", query="get cpu model"),
            call("agent_calculator", expression="15/100*240")]

    def check(self, result, model_calls):
        self.assertTrue(result.success, result.message)
        self.assertEqual(len(self.pc.calls), 1)
        self.assertIn("16 GB", result.message)
        self.assertIn("= 36", result.message)
        self.assertNotIn("execution limit", result.message)
        self.assertEqual(len(self.sent), model_calls)
        self.assertEqual(self.tasks.list_tasks(1)[0]["status"], "completed")

    def test_variant_calls_after_success_end_the_task(self):
        result = self.resolve(
            self.MIXED, *self.DONE,
            call("agent_calculator", expression="240*15/100"))
        self.check(result, 3)
        self.assertEqual(len(self.steps()), 2)
        self.assertIn("Every required operation has succeeded", self.sent[2][-1])

    def test_repeating_a_finished_call_ends_the_task(self):
        self.check(self.resolve(self.MIXED, *self.DONE, self.DONE[0]), 3)

    def test_invalid_decision_after_success_ends_the_task(self):
        self.check(self.resolve(self.MIXED, *self.DONE, {"decision": "plan"}), 3)

    def test_planner_timeout_after_success_ends_the_task(self):
        self.check(self.resolve(self.MIXED, *self.DONE, requests.Timeout()), 3)

    def test_final_answer_cannot_omit_a_successful_result(self):
        result = self.resolve(self.MIXED, *self.DONE, final("15% of 240 is 36."))
        self.check(result, 3)
        self.assertIn("From this PC:", result.message)

    def test_a_different_action_is_still_allowed(self):
        result = self.run_agent(
            "find the latest widget count and note it",
            call("research", topic="widget count"),
            call("notes", query="note the widget count"),
            final("1,200, noted."))
        self.assertEqual(len(self.notes.calls), 1)
        self.assertTrue(result.success, result.message)

    def test_a_second_subject_can_still_be_researched(self):
        self.run_agent(
            "compare the latest widget count with the latest sprocket count",
            call("research", topic="widget count"),
            call("research", topic="sprocket count"),
            final("Both are 1,200."))
        self.assertEqual(self.research.topics, ["widget count", "sprocket count"])

    def test_genuine_question_after_success_is_kept(self):
        result = self.resolve(self.MIXED, *self.DONE,
                              ask("Which currency should the total use?"))
        self.assertIn("Which currency", result.message)
        self.assertIn("16 GB", result.message)


class Evidence(core.Harness):
    def setUp(self):
        super().setUp()
        self.llm = MagicMock()
        self.llm.generate_response.return_value = "Brief: the version is 4.1."
        self.web = object.__new__(ResearchTool)
        self.web.knowledge = MagicMock()
        self.web.knowledge.save_knowledge.return_value = 1
        self.web.research_pipeline = ResearchPipeline(
            self.llm, os.path.join(self.folder.name, "r.db"))
        self.router.close(wait=True)
        self.registry = ToolRegistry()
        for tool in (AgentCalculatorTool(), self.web):
            self.registry.register(tool)
        self.router = ToolRouter(self.registry)
        self.agent = AgentLoop(self.router, "http://model", "m",
                               task_manager=self.tasks)

    def tearDown(self):
        self.web.research_pipeline.close()
        super().tearDown()

    def ask_web(self, request, pages, answer):
        self.web._collect_pages = lambda topic: pages
        return self.run_agent(request, call("research", query=request),
                              final(answer))

    def test_newer_official_release_beats_an_older_article(self):
        result = self.ask_web(
            "What is the latest version of Gadgetlang? Find the release date.",
            [page("https://blog.example.com/a",
                  "The latest version of Gadgetlang is Gadgetlang 4.1, "
                  "released on October 7, 2025."),
             page("https://www.gadgetlang.org/downloads",
                  "Gadgetlang 4.3.2 Dec. 1, 2026 download. "
                  "Gadgetlang 4.4.0a2 is an alpha preview. "
                  "Gadgetlang 5.0 is expected next year.", "Downloads")],
            "The latest version is Gadgetlang 4.1.")
        self.assertIn("newest stable version found: 4.3.2 (Dec. 1, 2026) "
                      "[1, official source] https://www.gadgetlang.org/downloads",
                      result.message)
        self.assertIn("retrieved sources is 4.3.2", result.message)
        self.assertNotIn("The latest version is Gadgetlang 4.1", result.message)
        self.assertIn("[1] Downloads", result.message)
        self.assertIn("The sources disagree", result.message)

    def test_conflicting_population_figures_prefer_the_newer_period(self):
        pages = [
            page("https://facts.example.com/f",
                 "The population of Freedonia was 4,500,000 in 2023.",
                 "Population of Freedonia"),
            page("https://stats.gov.fd/pop",
                 f"The population of Freedonia was 4.2 million as of March {YEAR}. "
                 f"The population of Freedonia fell by 1,000,000 since 1990. "
                 f"The population of Freedonia is projected to be 3,000,000 by 2060.",
                 "Population of Freedonia"),
        ]
        # Worded so the model, not the fixed chain, chooses the figure.
        request = ("Find the current population of Freedonia and calculate "
                   "what 3 percent comes to.")
        self.web._collect_pages = lambda topic: pages
        result = self.run_agent(
            request, call("research", query=request),
            call("agent_calculator", expression="4500000*3/100"),
            call("agent_calculator", expression="4200000*3/100"),
            final("About 4,200,000 people; 3% is 126,000."))
        self.assertIn("preferred figure", self.sent[2][-1])
        self.assertIn("= 126000", result.message)
        self.assertNotIn("= 135000", result.message)
        self.assertIn(f"reference period: as of March {YEAR}", result.message)
        self.assertIn("official source", result.message)
        self.assertNotIn("do not establish a current figure", result.message)

    def test_another_places_figure_is_not_mistaken_for_the_subject(self):
        found = ranking.findings(
            "population of Freedonia", "current population of Freedonia",
            [page("https://stats.gov.fd/pop",
                  f"The population of Capital City was 9,000,000 in {YEAR}.")])
        self.assertEqual(found, [])

    def test_an_old_reference_period_is_not_called_current(self):
        result = self.ask_web(
            "What is the current population of Freedonia?",
            [page("https://stats.gov.fd/pop",
                  "The population of Freedonia was 4,500,000 in 2021.",
                  "Population of Freedonia")],
            "It is 4,500,000.")
        self.assertIn("do not establish a current figure", result.message)

    def test_publisher_authority_is_general(self):
        self.assertEqual(ranking.authority("https://www.stat.go.jp/x", "population"), 2)
        self.assertEqual(ranking.authority("https://census.gov/x", "population"), 2)
        self.assertEqual(ranking.authority(
            "https://gadgetlang.org/", "latest version of gadgetlang"), 2)
        self.assertEqual(ranking.authority(
            "https://freedonia.com/", "population of freedonia"), 0)
        self.assertEqual(ranking.authority(
            "https://gov.example.com/", "population"), 0)

    def test_official_listing_keeps_short_release_lines(self):
        browser = MagicMock()
        browser.url = "https://www.gadgetlang.org/downloads"
        rows = "".join(
            f"<li><a>Gadgetlang 4.{n}.0</a></li><li><span>May {n}, 2026</span></li>"
            for n in range(1, 25))
        browser.content.return_value = (
            f"<html><body><main><h1>All articles</h1><ul>{rows}</ul></main></body></html>")
        self.web.max_page_chars = 6000
        self.web.navigation_timeout = 1
        self.web._is_public_http_url = lambda url: True
        self.web._looks_like_challenge = lambda p: False
        found = self.web._extract_page(browser, browser.url,
                                       "latest version of gadgetlang")
        self.assertIn("Gadgetlang 4.24.0 May 24, 2026", found["content"])

    def test_a_primary_source_is_searched_for_and_put_first(self):
        self.web.max_results = 8
        searches = []

        def search(browser, topic):
            searches.append(topic)
            if topic.endswith(" official"):
                return [{"url": "https://gadgetlang.org/d", "title": "d"}]
            return [{"url": "https://blog.example.com/a", "title": "a"}]

        self.web._search_web = search
        results = self.web._search_results(None, "latest version of Gadgetlang")
        self.assertEqual(len(searches), 2)
        self.assertEqual(results[0]["url"], "https://gadgetlang.org/d")


if __name__ == "__main__":
    unittest.main()
