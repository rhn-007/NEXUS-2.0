"""
Follow-ups, deterministic sums and conversions, and research reliability.

Real assistant path, router, intent runner and research ranking; the model and
web pages are faked. Places and figures are invented.
"""

import os
import time
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import Error as PlaywrightError

from core.exchanges import ExchangeLog
from core.intent import IntentFastPath
from core.intent_runner import IntentRunner
from core.planner import Plan
from research import ranking
from research.pipeline import ResearchPipeline
from tests import test_intelligence_core as core
from tests.test_streaming import load_assistant_class
from tools.conversion import solve
from tools.research import ResearchTool
from tools.response import ToolResponse

YEAR = time.localtime().tm_year
FIGURES = {"freedonia": ("9.5 million", 9500000.0),
           "sylvania": ("4.2 million", 4200000.0)}


def research_stub(tool):
    def research(topic, research_question=None):
        tool.topics.append(topic)
        place = next(name for name in FIGURES if name in topic.lower())
        value, amount = FIGURES[place]
        url = f"https://stats.gov.{place[:2]}/pop"
        return ToolResponse.success(
            f"The population of {place.title()} was {value} [1] {url}",
            {"sources": [{"url": url, "title": "Statistics Office"}],
             "findings": [{"kind": "figure", "value": value, "amount": amount,
                           "period": "March 2026", "year": YEAR, "projection": False,
                           "basis": "reported figure", "official": True, "url": url}],
             "retrieved_at": "2026-12-01"})

    return research


class Chat:
    def plan(self, text, recent=None):
        return Plan(kind="chat")


class History:
    def __init__(self):
        self.messages = []

    def add_user_message(self, text):
        self.messages.append({"role": "user", "content": text})

    def add_assistant_message(self, text):
        self.messages.append({"role": "assistant", "content": text})

    def get_context(self):
        return [{"role": "system", "content": "You are NEXUS."}] + [
            dict(item) for item in self.messages[-12:]]


class Session(core.Harness):
    def setUp(self):
        super().setUp()
        self.registry.register(core.PcInfo())
        self.research.research_topic = research_stub(self.research)

        cls = load_assistant_class()
        a = cls.__new__(cls)
        for name in ("language_learner", "input_manager", "speaker", "memory",
                     "observer", "llm"):
            setattr(a, name, MagicMock())
        a.language_learner.observe.return_value = None
        a.language_learner.get_context.return_value = None
        a.memory.facts_context.return_value = None
        a.llm.generate_response.return_value = "A short explanation."
        a.llm.last_stats = None
        a.response_style = MagicMock()
        a.response_style.refine.side_effect = lambda text: text
        a.conversation = History()
        a.exchanges = ExchangeLog()
        a.check_knowledge = lambda text: None
        a.check_memory = lambda text: None
        a.get_relevant_knowledge = lambda text: None
        a.intent_fast = IntentFastPath()
        a.intent = IntentRunner(self.router, a.intent_fast, Chat(),
                                lambda *args: "")
        self.nexus = a

    def say(self, text):
        with patch("core.agent_loop.requests.post",
                   side_effect=AssertionError("no planning call expected")):
            return self.nexus.process_input(text)

    def chat_context(self):
        return str(self.nexus.llm.generate_response.call_args[0][1])


class Continuity(Session):
    ASK = "What is the population of Freedonia?"

    def test_first_question_figure_after_unrelated_exchanges(self):
        self.say(self.ASK)
        self.say("what is 12 * 8")
        for number in range(8):
            self.say(f"Explain how a lever works, part {number}")
        calls = self.nexus.llm.generate_response.call_count
        answer = self.say("What was the population figure from my first question?")
        self.assertIn("9.5 million", answer)
        self.assertIn("https://stats.gov.fr/pop", answer)
        self.assertIn("March 2026", answer)
        self.assertEqual(self.nexus.llm.generate_response.call_count, calls)
        self.assertEqual(len(self.research.topics), 1)

    def test_calculation_on_a_researched_figure_keeps_its_source(self):
        self.say(self.ASK)
        answer = self.say("now calculate 3% of that")
        self.assertIn("285000", answer)
        self.assertIn("https://stats.gov.fr/pop", answer)
        self.assertIn("March 2026", answer)
        self.assertEqual(len(self.research.topics), 1)
        self.nexus.llm.generate_response.assert_not_called()

    def test_named_figure_skips_a_later_unrelated_sum(self):
        self.say(self.ASK)
        self.say("what is 12 * 8")
        self.assertIn("4750000", self.say("what is half of the population figure"))
        self.assertIn("192", self.say("what is 12 * 8") and self.say("double it"))

    def test_what_about_another_subject_looks_it_up(self):
        self.say(self.ASK)
        answer = self.say("what about Sylvania?")
        self.assertIn("4.2 million", answer)
        self.assertIn("sylvania", self.research.topics[-1].lower())
        self.assertIn("126000", self.say("calculate 3% of that"))

    def test_source_follow_up(self):
        self.say(self.ASK)
        answer = self.say("what source was that?")
        self.assertIn("official source", answer)
        self.assertIn("https://stats.gov.fr/pop", answer)

    def test_a_new_topic_does_not_see_old_research(self):
        self.say(self.ASK)
        self.say("Explain how a lever works")
        context = self.chat_context()
        self.assertNotIn("9.5 million", context)
        self.assertIn(self.ASK, context)

    def test_a_question_about_the_research_still_sees_it(self):
        self.say(self.ASK)
        self.say("Why do you think that is so low?")
        self.assertIn("9.5 million", self.chat_context())

    def test_asking_what_was_asked(self):
        self.say(self.ASK)
        self.say("what is 2 + 2")
        self.assertIn(self.ASK, self.say("what did I ask first?"))

    def test_an_ambiguous_number_is_asked_about(self):
        self.nexus.llm.generate_response.return_value = "It has 3 parts and 7 joints."
        self.say("Explain how a lever works")
        answer = self.say("double that")
        self.assertIn("Which number", answer)

    def test_commands_and_plain_questions_are_not_taken_over(self):
        log = ExchangeLog()
        log.record(self.ASK, "9.5 million", [{"kind": "figure", "amount": 1.0,
                                              "value": "1", "url": "u"}])
        for text in ("play that song", "open it", "close this window",
                     "what is the answer to life", "what about my cpu",
                     "what is RAM", "type that into notepad", "do it again"):
            with self.subTest(text=text):
                found = log.resolve(text)
                self.assertFalse(found.reply or found.rewritten, found)

    def test_the_first_exchange_survives_a_long_session(self):
        log = ExchangeLog()
        for number in range(250):
            log.record(f"question {number}", "answer")
        self.assertEqual(len(log.items), 100)
        self.assertEqual(log.items[0].question, "question 0")
        self.assertEqual(log.items[-1].question, "question 249")


class SumsAndConversions(Session):
    CASES = {
        "what is the square root of 144": "12",
        "sqrt(81)+3": "12",
        "what is 2 to the power of 10": "1024",
        "half of 90": "45",
        "what is 7 squared": "49",
        "what's 1,250 * 4": "5000",
        "convert 5 km to miles": "3.106855961 mi",
        "how many pounds is 70 kg": "154.3235835 lb",
        "100 F in celsius": "37.77777778 °C",
        "how many minutes in 2.5 hours": "150 min",
        "convert 2 gb to mb": "2048 MB",
        "what is 90 km/h in mph": "55.9234073 mph",
    }

    def test_each_is_answered_without_the_model(self):
        for text, expected in self.CASES.items():
            with self.subTest(text=text):
                self.assertIn(expected, self.say(text))
        self.nexus.llm.generate_response.assert_not_called()
        self.assertEqual(self.research.topics, [])

    def test_conversion_result_can_be_reused(self):
        self.say("convert 2 gb to mb")
        self.assertIn("4096", self.say("double it"))

    def test_divide_by_zero_is_reported(self):
        self.assertIn("Cannot divide by zero", self.say("what is 5 / 0"))

    def test_text_that_is_not_wholly_a_sum_is_left_alone(self):
        for text in ("9/11", "24/7", "what happened on 9 11", "5 km",
                     "convert 5 km to kg", "what is half of 90 and open notepad",
                     "how many people are in 3 countries", "version 3.12",
                     "add 5 to my list", "I am 5 feet in the air",
                     "1-800-555", "half of the time I forget"):
            with self.subTest(text=text):
                self.assertIsNone(solve(text))


TOPIC = "current population of Freedonia"
FILLER = " ".join(
    f"Paragraph {n} describes background material about the topic in plain words."
    for n in range(12))
OFFICIAL = "https://stats.gov.fd/pop"
WIKI = "https://en.wikipedia.org/wiki/Freedonia"


def page(url, text, title="Population of Freedonia", published=""):
    return {"url": url, "title": title, "publisher": url.split("/")[2],
            "content": text + " " + FILLER, "published_at": published}


class Research(core.Harness):
    def setUp(self):
        super().setUp()
        llm = MagicMock()
        llm.generate_response.return_value = "Brief."
        web = object.__new__(ResearchTool)
        web.knowledge = MagicMock()
        web.research_pipeline = ResearchPipeline(
            llm, os.path.join(self.folder.name, "r.db"))
        self.web, self.llm = web, llm

    def tearDown(self):
        self.web.research_pipeline.close()
        super().tearDown()

    def ask(self, *pages):
        self.web._collect_pages = lambda topic: list(pages)
        return self.web.research_topic(TOPIC, f"What is the {TOPIC}?")

    def test_official_figure_beats_a_newer_general_reference(self):
        result = self.ask(
            page(WIKI, f"The population of Freedonia was 4,500,000 in April {YEAR}."),
            page(OFFICIAL, "The population of Freedonia was 4,200,000 as of "
                           f"March {YEAR}."))
        first = result.data["findings"][0]
        self.assertEqual((first["url"], first["official"]), (OFFICIAL, True))
        self.assertIn("general reference", result.message)
        self.assertIn("because it is from an official source", result.message)

    def test_an_official_total_named_only_in_the_heading_is_read(self):
        result = self.ask(
            page(WIKI, f"The population of Freedonia was 4,500,000 in April {YEAR - 1}."),
            page(OFFICIAL, f"Total population: 4,210 thousand (April 1, {YEAR}).",
                 "Statistics Bureau of Freedonia"))
        self.assertEqual(result.data["findings"][0]["url"], OFFICIAL)
        self.assertEqual(result.data["findings"][0]["amount"], 4210000.0)

    def test_another_total_is_not_borrowed_from_the_heading(self):
        for text, url in (
                ("The total population of Sylvania was 9,000,000.", OFFICIAL),
                ("Total population: 9,000,000.", "https://blog.example.com/a")):
            with self.subTest(url=url, text=text):
                self.assertEqual(ranking.findings(TOPIC, TOPIC, [
                    page(url, text, "Statistics Bureau of Freedonia")]), [])

    def test_much_newer_data_beats_an_old_official_figure(self):
        result = self.ask(
            page(OFFICIAL, f"The population of Freedonia was 3,000,000 in {YEAR - 6}."),
            page("https://news.example.com/n",
                 f"The population of Freedonia was 4,200,000 in {YEAR}."))
        self.assertEqual(result.data["findings"][0]["amount"], 4200000.0)
        self.assertIn("No official source gave me this figure", result.message)
        self.assertIn(OFFICIAL, result.message)

    def test_missing_publication_date_and_reference_period_are_stated(self):
        result = self.ask(
            page(OFFICIAL, f"The population of Freedonia was 4,200,000 in {YEAR}."))
        self.assertIn("official source, no publication date found", result.message)
        self.assertIn("not a real-time count", result.message)
        self.assertNotIn("New knowledge entries", result.message)
        self.llm.generate_response.assert_not_called()

    def test_figures_that_disagree_are_both_shown(self):
        result = self.ask(
            page(OFFICIAL, f"The population of Freedonia was 4,200,000 in {YEAR}."),
            page("https://news.example.com/n",
                 f"The population of Freedonia was 4,900,000 in {YEAR}."))
        self.assertIn("4,200,000", result.message)
        self.assertIn("4,900,000", result.message)
        self.assertIn("The sources disagree", result.message)

    def test_unreadable_pages_are_recorded_and_not_cited(self):
        browser = MagicMock()
        browser.contexts = [MagicMock()]
        broken, empty = "https://census.gov.fd/a", "https://stats.gov.fd/b"
        news = "https://news.example.com/n"

        def extract(tab, url, topic=""):
            if url == broken:
                raise PlaywrightError("blocked")
            if url == empty:
                return None
            return page(news, f"The population of Freedonia was 4,200,000 in {YEAR}.")

        self.web._unread = __import__("threading").local()
        with patch("tools.research.sync_playwright"), \
             patch.object(self.web, "_connect_to_opera", return_value=browser), \
             patch.object(self.web, "_search_results", return_value=[
                 {"url": url} for url in (broken, empty, news)]), \
             patch.object(self.web, "_extract_page", side_effect=extract):
            result = self.web.research_topic(TOPIC, f"What is the {TOPIC}?")
        self.assertEqual(result.data["unread"], [broken, empty])
        self.assertEqual([item["url"] for item in result.data["sources"]], [news])
        self.assertIn("I could not get it from: " + broken, result.message)

    def test_nothing_readable_is_a_failure_with_no_figure(self):
        self.web._unread = __import__("threading").local()

        def collect(topic):
            self.web._note_unread(OFFICIAL)
            return []

        self.web._collect_pages = collect
        result = self.web.research_topic(TOPIC)
        self.assertFalse(result.success)
        self.assertIn(OFFICIAL, result.message)
        self.assertEqual(result.data.get("findings", []), [])


class ResearchThenSum(Session):
    def test_research_then_percentage_needs_no_model(self):
        from core.agent_loop import AgentLoop
        self.nexus.intent.agent_loop = AgentLoop(
            self.router, "http://model", "m", task_manager=self.tasks)
        answer = self.say(
            "Find the current population of Freedonia and calculate 3% of it")
        self.assertIn("285000", answer)
        self.assertIn("https://stats.gov.fr/pop", answer)
        self.assertEqual(len(self.research.topics), 1)
        self.nexus.llm.generate_response.assert_not_called()
        self.assertIn("285000", self.say(
            "what was the calculation result from my first question?"))

    def test_an_internal_error_is_not_answered_by_the_model(self):
        class Breaks:
            def run(self, text, recent=None):
                raise KeyError("boom")

        self.nexus.intent.agent_loop = Breaks()
        answer = self.say(
            "Find the current population of Freedonia and calculate 3% of it")
        self.assertIn("Something went wrong", answer)
        self.nexus.llm.generate_response.assert_not_called()

    def test_system_reading_and_a_sum_are_both_done_without_the_model(self):
        answer = self.say("how much RAM do I have and what is 15% of 240")
        self.assertIn("16 GB", answer)
        self.assertIn("36", answer)
        self.nexus.llm.generate_response.assert_not_called()

    def test_a_sum_that_could_not_run_is_admitted(self):
        class Declines:
            def run(self, text, recent=None):
                return None

        self.nexus.intent.agent_loop = Declines()
        answer = self.say("Find the current population of Freedonia and then "
                          "work out what a tenth of it would be")
        self.assertIn("9.5 million", answer)
        self.assertIn("I did not run the calculation", answer)




class PromptSize(Session):
    def test_saved_material_sent_to_the_model_is_bounded(self):
        cls = type(self.nexus)
        item = cls.__new__(cls)
        item.knowledge = MagicMock()
        item.knowledge.search.return_value = [
            {"id": number, "topic": "population of Freedonia",
             "title": "population of Freedonia", "content": "x" * 5000,
             "source_name": "n", "source_url": "u",
             "verification_status": "unverified", "confidence": 0.0}
            for number in range(5)]
        item.research_tool = MagicMock()
        item.research_tool.research_pipeline.retrieve_context.return_value = None
        found = item.get_relevant_knowledge("tell me about the population of Freedonia")
        self.assertLessEqual(len(found), 3000)

    def test_old_research_answers_do_not_grow_an_unrelated_prompt(self):
        log = ExchangeLog()
        answer = "Freedonia facts. " * 300
        log.record("What is the population of Freedonia?", answer,
                   [{"kind": "figure", "url": "u"}])
        context = [{"role": "assistant", "content": answer.strip()},
                   {"role": "user", "content": "Explain how a lever works"}]
        sent = log.quiet_unrelated_research("Explain how a lever works", context)
        self.assertLess(sum(len(m["content"]) for m in sent), 200)
        self.assertEqual(context[0]["content"], answer.strip())


class ReviewedCases(Session):
    def log(self, *exchanges):
        log = ExchangeLog()
        for question, answer in exchanges:
            facts = ([{"kind": "figure", "value": "9.5 million", "amount": 9500000.0,
                       "url": "u"}] if "population" in question else [])
            log.record(question, answer, facts)
        return log

    ASKED = ("What is the population of Freedonia?", "9.5 million")

    def test_a_subgroup_total_is_not_the_national_one(self):
        for text in ("The total population aged 65 and over was 1,200,000.",
                     "The foreign national population was 1,300,000."):
            with self.subTest(text=text):
                self.assertEqual(ranking.findings(TOPIC, TOPIC, [
                    page(OFFICIAL, text, "Statistics Bureau of Freedonia")]), [])

    def test_scale_words_are_applied_before_the_operation(self):
        self.assertIn("1500000000", solve("what is half of 3 billion")[0])
        self.assertIn("2000000", solve("double 1 million")[0])

    def test_dates_after_a_wake_word_are_not_sums(self):
        for text in ("nexus 24/7", "ok 9/11", "find 1-800-555"):
            with self.subTest(text=text):
                self.assertIsNone(solve(text))

    def test_numbers_from_a_reply_keep_their_scale_and_sign(self):
        log = self.log(("how big is it", "About 9.5 million people."))
        self.assertIn("19000000", log.resolve("double that").reply)
        log = ExchangeLog()
        log.record("what is 3 - 8", *solve("what is 3 - 8"))
        self.assertIn("= 25", log.resolve("what is that squared").reply)

    def test_a_named_exchange_is_not_swapped_for_the_last(self):
        log = self.log(("how does a lever work", "It has 3 parts."),
                       ("what's my volume", "Volume is at 40 percent."))
        self.assertIn("3*2 = 6",
                      log.resolve("double the number from my first question").reply)

    def test_world_questions_are_not_answered_from_the_session(self):
        log = self.log(self.ASKED)
        for text in ("what was the result of the first world war",
                     "what is the population of the second largest city in spain",
                     "what about lunch", "i meant open chrome", "no, i meant spotify",
                     "what about its area", "what about the gdp",
                     "how about some music"):
            with self.subTest(text=text):
                found = log.resolve(text)
                self.assertFalse(found.reply or found.rewritten, found)

    def test_a_lowercase_two_word_subject_can_be_swapped(self):
        log = self.log(("what is the population of new freedonia", "9.5 million"))
        self.assertEqual(log.resolve("what about sylvania").rewritten,
                         "what is the population of sylvania")

    def test_age_questions_without_a_lookup_go_to_the_model(self):
        log = self.log(("tell me about pyramids", "They are very old."))
        self.assertFalse(log.resolve("how old is it?").reply)

    def test_the_conflict_reason_is_true(self):
        note = ranking.conflict_note([
            {"kind": "figure", "official": False, "year": 2025,
             "projection": False, "period": "2025"},
            {"kind": "figure", "official": False, "year": 2026,
             "projection": False, "period": "2026"}])
        self.assertNotIn("most recent", note)

    def test_a_short_why_keeps_the_research_it_refers_to(self):
        log = self.log(self.ASKED)
        context = [{"role": "assistant", "content": "9.5 million"}]
        self.assertEqual(log.quiet_unrelated_research("Why so low?", context), context)

    def test_the_second_question_stays_the_second(self):
        log = self.log(*[(f"question {n}", "answer") for n in range(1, 151)])
        self.assertIn("question 2\"", log.resolve("what was my second question").reply)


if __name__ == "__main__":
    unittest.main()
