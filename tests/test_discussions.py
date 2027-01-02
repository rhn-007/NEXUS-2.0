"""
Telling apart session history, the active discussion, earlier discussions and
follow-ups.

Real assistant path, conversation window and history compaction. The model, the
web and the saved-knowledge search are faked, so this checks what NEXUS selects
and sends, not how a real model words its replies.
"""

import os
import tempfile
import unittest
from unittest.mock import MagicMock

from ai.ollama import compact_history
from core.conversation import ConversationManager
from core.exchanges import ExchangeLog
from tests.test_maturity import Session, load_assistant_class

FIRST = "Find the population of Freedonia."
RAM = "Explain the difference between RAM and storage."
ROBOTS = "Tell me something interesting about robotics."
AI = "Explain something about artificial intelligence."
SOFT = "Tell me something interesting about soft robotics."
MORE = "Tell me more about it."
EXAMPLE = "Give me another example."
ORIGIN = "What was the original topic?"

# The kind of saved entry that leaked into the reported answer.
PAPER = {
    "id": 1, "topic": "autonomous vehicles",
    "title": "A review on autonomous vehicles: progress, methods, and challenges",
    "content": "This original review covers the topic with another example. "
               "Tell more about it.",
    "source_name": "Journal", "source_url": "https://example.org/av",
    "verification_status": "unverified", "confidence": 0.5,
}


class Discussions(Session):
    def setUp(self):
        super().setUp()
        nexus = self.nexus
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        nexus.conversation = ConversationManager(os.path.join(folder.name, "c.db"))
        self.addCleanup(nexus.conversation.close)
        # Use the real knowledge selection over a fake store.
        del nexus.get_relevant_knowledge
        nexus.knowledge = MagicMock()
        text = (PAPER["title"] + " " + PAPER["content"]).lower()
        nexus.knowledge.search.side_effect = (
            lambda keyword, limit=5: [PAPER] if keyword.lower() in text else [])
        nexus.research_tool = MagicMock()
        nexus.research_tool.research_pipeline.retrieve_context.return_value = None
        self.assertIsInstance(nexus, load_assistant_class())

    def run_script(self, *texts):
        answer = ""
        for number, text in enumerate(texts):
            self.nexus.llm.generate_response.return_value = f"Reply {number}."
            answer = self.say(text)
        return answer

    def reported(self):
        self.run_script(FIRST, RAM, "What is the capital of Japan?",
                        "What is 3% of that population?", ROBOTS, AI,
                        "What was the first thing I asked you?", SOFT, MORE, EXAMPLE)

    def prompt(self):
        """The messages as the model would receive them."""
        message, context = self.nexus.llm.generate_response.call_args[0][:2]
        messages = [{"role": "system", "content": "SYSTEM"}] + list(context)
        if messages[-1] != {"role": "user", "content": message}:
            messages.append({"role": "user", "content": message})
        return " ".join(m["content"] for m in compact_history(messages)[0])

    def calls(self):
        return self.nexus.llm.generate_response.call_count

    def test_reported_sequence_original_topic(self):
        self.reported()
        calls = self.calls()
        answer = self.say(ORIGIN)
        self.assertIn(ROBOTS, answer)
        self.assertIn("soft robotics", answer)
        self.assertNotIn("autonomous", answer)
        self.assertEqual(self.calls(), calls)

    def test_follow_ups_keep_the_subject_after_the_window_moves_on(self):
        self.reported()
        self.run_script(MORE)
        # The opening question has left the three-exchange window.
        window = [m["content"] for m in self.nexus.conversation.get_context()]
        self.assertNotIn(SOFT, window)
        prompt = self.prompt()
        self.assertIn("Latest subject: " + SOFT, prompt)
        self.assertIn("It began with: " + ROBOTS, prompt)
        self.assertNotIn("autonomous", prompt)

    def test_each_immediate_follow_up(self):
        for text in (MORE, EXAMPLE, "Why is that?", "Go on."):
            with self.subTest(text=text):
                self.run_script(SOFT, text)
                self.assertIn(SOFT, self.prompt())
                self.assertNotIn("autonomous", self.prompt())

    def test_first_question_is_session_history_not_the_active_topic(self):
        self.reported()
        self.assertIn(FIRST, self.say("What was the first thing I asked you?"))
        self.assertNotIn(FIRST, self.say(ORIGIN))

    def test_return_to_an_older_discussion_then_follow_up(self):
        self.run_script(ROBOTS, SOFT, RAM, AI)
        answer = self.say("Go back to the robotics discussion.")
        self.assertIn(SOFT, answer)
        self.assertIn(ROBOTS, self.say(ORIGIN))
        self.run_script(MORE)
        self.assertIn("It began with: " + ROBOTS, self.prompt())
        self.assertNotIn("It began with: " + AI, self.prompt())

    def test_what_came_before_another_topic(self):
        self.reported()
        answer = self.say(
            "What were we discussing before artificial intelligence?")
        self.assertIn(ROBOTS, answer)
        self.assertIn(
            "don't have an earlier question",
            self.say("What were we discussing before quantum computing?"))
        self.assertIn("Nothing came before", self.say(
            "What were we talking about before the population of Freedonia?"))

    def test_several_unrelated_discussions_stay_separate(self):
        log = ExchangeLog()
        for question in (FIRST, RAM, ROBOTS, AI, "Explain artificial hearts.", SOFT):
            log.record(question, "An answer.")
        found = [item.discussion for item in log.items]
        self.assertEqual(found, [1, 2, 3, 4, 5, 3])

    def test_related_questions_form_one_discussion(self):
        log = ExchangeLog()
        for question in (ROBOTS, "What are its limitations?", SOFT, MORE,
                         "open chrome", "How is soft robotics used in surgery?"):
            log.record(question, "An answer.")
        self.assertEqual([item.discussion for item in log.items],
                         [1, 1, 1, 1, 0, 1])

    def test_an_unclear_reference_lists_topics_instead_of_guessing(self):
        self.run_script(ROBOTS, AI)
        calls = self.calls()
        answer = self.say("What was that topic again?")
        self.assertTrue(answer.startswith("Which one do you mean"), answer)
        self.assertIn(ROBOTS, answer)
        self.assertIn(AI, answer)
        self.assertEqual(self.calls(), calls)

    def test_nothing_discussed_yet(self):
        self.assertIn("haven't asked me anything", self.say(
            "What was the first thing I asked you?"))
        self.assertNotIn("autonomous", self.say(ORIGIN))

    def test_saved_knowledge_still_used_for_its_own_subject(self):
        self.run_script("Tell me about autonomous vehicles.")
        self.assertIn("progress, methods, and challenges", self.prompt())

    def test_long_history_is_shortened_but_the_topic_survives(self):
        self.nexus.llm.generate_response.return_value = "word " * 1000
        for text in (SOFT, MORE, EXAMPLE, MORE, EXAMPLE):
            self.say(text)
        self.assertIn("It began with: " + SOFT, self.prompt())
        self.assertLess(len(self.prompt()), 6000)


if __name__ == "__main__":
    unittest.main()
