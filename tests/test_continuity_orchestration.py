"""
Referring back to earlier exchanges, and the agent not wasting model calls.

Real assistant path, router, agent loop and task store. The model and the web
are faked, so this says nothing about how a real model words its replies.
"""

import unittest

import requests

from core.agent_loop import clear_lookup
from core.exchanges import ExchangeLog, answer_numbers
from tests import test_intelligence_core as core
from tests.test_intelligence_core import call, final
from tests.test_maturity import Session

ASK = "What is the population of Freedonia?"
ROBOTS = "Tell me something interesting about robotics."
CAPITAL = "What is the capital of Freedonia?"


class Continuity(Session):
    def chat(self, text, reply):
        self.nexus.llm.generate_response.return_value = reply
        return self.say(text)

    def script(self):
        self.say(ASK)
        self.chat("Explain the difference between RAM and storage.",
                  "RAM is volatile; storage keeps data.")
        self.chat(CAPITAL, "The capital is Fredville, founded in 1802.")

    def no_more_model_calls(self):
        return self.nexus.llm.generate_response.call_count

    def test_earlier_figure_and_a_sum_on_it_after_other_questions(self):
        self.script()
        calls = self.no_more_model_calls()
        self.assertIn("9.5 million", self.say(
            "What was the population figure from my first question?"))
        self.assertIn("285000", self.say("What is 3% of that population?"))
        self.assertEqual(self.no_more_model_calls(), calls)
        self.assertEqual(len(self.research.topics), 1)

    def test_first_question_and_first_topic(self):
        self.chat(ROBOTS, "Unimate was an early robot.")
        self.say("what is 2 + 2")
        for text in ("What was the first thing I asked you?",
                     "What was the first topic we discussed?",
                     "what did I ask you first",
                     "what did we talk about first"):
            with self.subTest(text=text):
                self.assertIn(ROBOTS, self.say(text))

    def test_topic_just_explained(self):
        self.chat(ROBOTS, "Unimate was an early robot.")
        self.assertIn(ROBOTS, self.say("What was the topic you just explained?"))

    def test_follow_ups_reach_the_model_with_the_exchange(self):
        self.chat(ROBOTS, "Unimate was an early robot.")
        for text in ("Give me another interesting fact about it.",
                     "Explain that further."):
            with self.subTest(text=text):
                self.chat(text, "More about robots.")
                self.assertIn("Unimate", self.chat_context())

    def test_go_back_to_a_topic_then_use_that_figure(self):
        self.say(ASK)
        self.chat(ROBOTS, "Unimate was an early robot.")
        answer = self.say("Go back to the question about Freedonia.")
        self.assertIn(ASK, answer)
        self.assertIn("9.5 million", answer)
        self.assertIn("950000", self.say("what is 10% of that figure"))

    def test_two_matching_questions_get_one_short_question(self):
        self.script()
        answer = self.say("Go back to the question about Freedonia.")
        self.assertTrue(answer.startswith("Which one do you mean"), answer)
        self.assertIn(ASK, answer)
        self.assertIn(CAPITAL, answer)

    def test_what_did_you_say_about_an_old_subject_supplies_it(self):
        self.chat("Explain RAM and storage.", "RAM is volatile.")
        for number in range(5):
            self.chat(f"Explain levers, part {number}", "A lever pivots.")
        self.chat("what did you say about RAM?", "That RAM is volatile.")
        self.assertIn("RAM is volatile", self.chat_context())

    def test_the_first_one_is_left_to_the_model_with_the_exchange(self):
        self.chat(ROBOTS, "Unimate was an early robot.")
        for number in range(5):
            self.chat(f"Explain levers, part {number}", "A lever pivots.")
        self.chat("tell me more about the first one", "More.")
        self.assertIn("Unimate", self.chat_context())

    def test_a_missing_exchange_is_not_invented(self):
        answer = self.say("what was my first question")
        self.assertIn("haven't asked me anything", answer)
        self.say("what is 2 + 2")
        self.assertIn("no third question", self.say("what was my third question"))
        self.assertIn("don't have a population figure", self.say(
            "what was the population figure from my first question"))
        self.nexus.llm.generate_response.assert_not_called()

    def test_conversations_do_not_share_exchanges(self):
        first, second = ExchangeLog(), ExchangeLog()
        first.record(ASK, "9.5 million")
        self.assertIn("haven't asked", second.resolve("what was my first question").reply)


class Numbers(unittest.TestCase):
    REPORT = ("A census in 2020 counted 9,500,000 people [1], published "
              "12 March 2026.\nSources extracted: 5\nNew knowledge entries "
              "saved: 1\n[1] Office (page dated 2026-03-12): "
              "https://stats.gov.fd/2020/p2")

    def test_labels_are_not_offered_as_values(self):
        self.assertEqual(answer_numbers(self.REPORT), ["9500000"])

    def test_a_sum_on_that_population_needs_no_choosing(self):
        log = ExchangeLog()
        log.record("Find the population of Freedonia.", self.REPORT)
        log.record(CAPITAL, "Fredville, founded in 1802.")
        self.assertIn("285000", log.resolve("what is 3% of that population").reply)

    def test_two_real_figures_are_asked_about(self):
        log = ExchangeLog()
        log.record(ASK, "City 1,200,000 and country 9,500,000 in 2020.")
        reply = log.resolve("what is 3% of that population").reply
        self.assertIn("Which number", reply)
        self.assertNotIn("2020", reply)


class Orchestration(core.Harness):
    REQUEST = ("Find the current population of Freedonia and tell me whether "
               "it is large.")

    def test_a_clear_lookup_is_recognised(self):
        for text, expected in (
            (self.REQUEST, "Find the current population of Freedonia"),
            ("What is the latest version of Gadget?",
             "What is the latest version of Gadget"),
            ("Compare the population of Freedonia and Sylvania", ""),
            ("Find the population of Freedonia and Sylvania", ""),
            ("Check my RAM and find the price of it", ""),
            ("What is the latest price?", ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(clear_lookup(text), expected)

    def test_the_lookup_runs_first_and_one_call_writes_the_answer(self):
        result = self.run_agent(self.REQUEST, final("The count is 1,200."))
        self.assertTrue(result.success, result.message)
        self.assertEqual((len(self.research.topics), len(self.sent)), (1, 1))

    def test_asking_again_and_again_costs_one_call(self):
        ask = {"decision": "ask", "message": "Shall I search the web for it?"}
        result = self.run_agent(self.REQUEST, ask, ask, ask)
        self.assertEqual(len(self.research.topics), 1)
        self.assertLessEqual(len(self.sent), 2)
        self.assertIn("1,200", result.message)

    def test_repeating_the_finished_lookup_does_not_run_it_again(self):
        again = call("research", query=self.REQUEST)
        result = self.run_agent(self.REQUEST, again, again)
        self.assertEqual(len(self.research.topics), 1)
        self.assertTrue(result.success, result.message)

    def test_a_failed_lookup_is_reported_without_planning(self):
        self.research.fail = True
        result = self.run_agent("What is the latest version of Gadget?")
        self.assertFalse(result.success)
        self.assertIn("couldn't retrieve", result.message)
        self.assertEqual((len(self.research.topics), self.sent), (1, []))

    def test_the_search_is_for_the_fact_not_the_action(self):
        for request in ("find the population of Freedonia and note it",
                        "find the latest widget count and note it"):
            with self.subTest(request=request):
                self.research.topics.clear()
                self.run_agent(request, call("notes", query="note the widget count"),
                               final("Noted."), final("Noted."))
                self.assertNotIn("note", self.research.topics[0])

    def test_planner_failure_after_the_lookup_keeps_the_result(self):
        result = self.run_agent(self.REQUEST, requests.Timeout("slow"))
        self.assertTrue(result.success, result.message)
        self.assertIn("1,200", result.message)

    def test_an_action_after_the_lookup_still_runs(self):
        result = self.run_agent(
            "find the latest widget count and note it",
            call("notes", query="note the widget count"), final("Noted."))
        self.assertEqual((len(self.research.topics), len(self.notes.calls)), (1, 1))
        self.assertTrue(result.success, result.message)


class Reviewed(unittest.TestCase):
    def log(self, *pairs):
        log = ExchangeLog()
        for question, answer in pairs:
            log.record(question, answer)
        return log

    def test_a_second_lookup_is_left_to_the_plan(self):
        for text in ("find the price of gold and tell me the price of silver",
                     "find the price of gold and then what is the price of silver",
                     "What is the price of gold? What is the price of silver?"):
            with self.subTest(text=text):
                self.assertEqual(clear_lookup(text), "")

    def test_a_named_subject_never_gets_another_ones_number(self):
        log = self.log((ASK, "About 9.5 million."))
        self.assertNotIn("285000", log.resolve(
            "what is 3% of the Ruritania population").reply)

    def test_the_latest_population_question_is_meant(self):
        log = ExchangeLog()
        log.record(ASK, "9.5 million", [{"kind": "figure", "amount": 9500000.0,
                                         "value": "9.5 million", "url": "u"}])
        log.record("How many people live in Sylvania?", "About 4,000,000 people.")
        self.assertIn("120000", log.resolve("what is 3% of that population").reply)

    def test_two_plausible_figures_are_asked_about(self):
        for answer, ask_about in (
                ("A town of 850 residents, in a county of 120,000.",
                 "10% of that population"),
                ("The capital has 2 million; Freedonia has 9500000.",
                 "half of that population"),
                ("It is $1999, or $49 a month.", "10% of that figure")):
            with self.subTest(answer=answer):
                log = self.log(("tell me about it all", answer))
                self.assertIn("Which number", log.resolve(ask_about).reply)

    def test_a_world_war_is_not_the_first_exchange(self):
        log = self.log(("Explain levers", "They pivot."),
                       ("Tell me about the first world war", "It began in 1914."))
        self.assertIn("1914", log.resolve(
            "go back to the question about the first world war").reply)

    def test_a_figure_asked_for_in_other_words_is_found(self):
        log = self.log(("How many people live in Freedonia?", "About 9.5 million."))
        self.assertIn("9.5 million", log.resolve(
            "what was the population figure from my first question").reply)

    def test_ordinary_requests_at_the_start_reach_the_model(self):
        for text in ("how do I word my first question in a job interview",
                     "help me write my first request for a raise"):
            with self.subTest(text=text):
                self.assertFalse(ExchangeLog().resolve(text).reply)

    def test_questions_about_the_chat_are_not_topics_or_counted(self):
        log = self.log(("Explain RAM.", "Volatile."), ("Explain levers.", "Pivot."))
        for text in ("what did you say about RAM?", "what was my last question"):
            log.record(text, "Explain levers.")
        self.assertIn("I answered: Volatile", log.resolve(
            "go back to the question about RAM").reply)
        self.assertIn("RAM", log.resolve("what did I ask before that").reply)
        self.assertIn("no third", log.resolve("what was my third question").reply)


if __name__ == "__main__":
    unittest.main()
