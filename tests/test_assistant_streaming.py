"""Tests for Assistant streaming, controls, Markdown and generative UI (no Qt).

These cover the logic. How the page looks and feels, and a real Ollama
stream on Windows, still have to be checked by running the application.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from ai.ollama import OllamaClient, read_stream
from core.conversation import ConversationManager
from desktop import chat_model, genui
from desktop.markdown_render import highlight, inline, render


class FakeResponse:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def iter_lines(self):
        for chunk in self.chunks:
            yield json.dumps(chunk).encode()

    def close(self):
        self.closed = True


def chunks(*pieces, done=True):
    items = [{"message": {"role": "assistant", "content": p}, "done": False} for p in pieces]
    if done:
        items.append({"message": {"content": ""}, "done": True, "eval_count": 3})
    return items


class StreamStopTests(unittest.TestCase):

    def test_pieces_arrive_one_by_one(self):
        seen = []
        data = read_stream(FakeResponse(chunks("Hel", "lo")), seen.append)
        self.assertEqual(seen, ["Hel", "lo"])
        self.assertEqual(data["message"]["content"], "Hello")
        self.assertFalse(data["incomplete"])

    def test_stop_keeps_the_text_so_far_and_closes_the_stream(self):
        seen = []
        stop = {"now": False}

        def on_text(piece):
            seen.append(piece)
            if len(seen) == 2:
                stop["now"] = True

        response = FakeResponse(chunks("a", "b", "c", "d"))
        data = read_stream(response, on_text, lambda: stop["now"])
        self.assertEqual(data["message"]["content"], "ab")
        self.assertTrue(data["cancelled"])
        self.assertTrue(data["incomplete"])
        self.assertTrue(response.closed)

    def test_no_stop_function_behaves_as_before(self):
        data = read_stream(FakeResponse(chunks("x")), lambda p: None, None)
        self.assertNotIn("cancelled", data)

    def test_client_cancel_flag_is_cleared_for_the_next_reply(self):
        client = OllamaClient()
        client.request_cancel()
        self.assertTrue(client.cancel_event.is_set())
        with mock.patch.object(client, "_generate_response", return_value="ok"):
            client.generate_response("hi")
        self.assertFalse(client.cancel_event.is_set())


class ConversationTests(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.manager = ConversationManager(os.path.join(self.folder.name, "t.db"))

    def tearDown(self):
        self.manager.connection.close()
        self.folder.cleanup()

    def test_new_conversation_is_separate_and_old_one_is_kept(self):
        self.manager.add_user_message("first question")
        self.manager.add_assistant_message("first answer")
        old = self.manager.conversation_id
        new = self.manager.new_conversation()
        self.assertNotEqual(old, new)
        self.assertEqual(self.manager.get_context(), [])
        self.manager.add_user_message("second question")

        listed = {item["id"]: item for item in self.manager.list_conversations()}
        self.assertEqual(listed[old]["title"], "first question")
        self.assertEqual(listed[old]["messages"], 2)
        self.assertEqual(listed[new]["title"], "second question")

    def test_switch_restores_context_and_transcript(self):
        self.manager.add_user_message("q")
        self.manager.add_assistant_message("a")
        old = self.manager.conversation_id
        self.manager.new_conversation()
        self.manager.switch_conversation(old)
        self.assertEqual([m["content"] for m in self.manager.get_context()], ["q", "a"])
        self.assertEqual([r["role"] for r in self.manager.get_transcript()], ["user", "assistant"])

    def test_regenerate_removes_the_exchange_from_context_only(self):
        self.manager.add_user_message("q")
        self.manager.add_assistant_message("a")
        self.manager.drop_last_exchange_from_context()
        self.assertEqual(self.manager.get_context(), [])
        self.assertEqual(len(self.manager.get_transcript()), 2)     # nothing deleted


class ChatLogTests(unittest.TestCase):

    def test_streaming_then_done_uses_the_final_text(self):
        log = chat_model.ChatLog()
        log.add_user("hi")
        log.begin_assistant()
        log.append("raw ")
        log.append("text")
        self.assertEqual(log.current().text, "raw text")
        message = log.finish("Final text, sir.")
        self.assertEqual((message.status, message.text), (chat_model.DONE, "Final text, sir."))
        self.assertIsNone(log.current())

    def test_stop_keeps_partial_text_and_is_labelled(self):
        log = chat_model.ChatLog()
        log.begin_assistant()
        log.append("partial")
        message = log.finish(chat_model.STOPPED_NOTE)
        self.assertEqual((message.status, message.text), (chat_model.STOPPED, "partial"))

    def test_dropped_connection_is_interrupted(self):
        log = chat_model.ChatLog()
        log.begin_assistant()
        log.append("part")
        message = log.finish("(The reply was cut off because the connection to Ollama dropped.)")
        self.assertEqual((message.status, message.text), (chat_model.INTERRUPTED, "part"))

    def test_error_is_an_error(self):
        log = chat_model.ChatLog()
        log.begin_assistant()
        message = log.finish("Ollama is not running", failed=True)
        self.assertEqual((message.status, message.text), (chat_model.ERROR, "Ollama is not running"))

    def test_only_one_streaming_message_at_a_time(self):
        log = chat_model.ChatLog()
        self.assertIs(log.begin_assistant(), log.begin_assistant())

    def test_regenerate_rules(self):
        log = chat_model.ChatLog()
        self.assertFalse(log.can_regenerate())
        log.add_user("question")
        log.begin_assistant()
        self.assertFalse(log.can_regenerate())       # still generating
        log.finish("answer")
        self.assertTrue(log.can_regenerate())
        self.assertEqual(log.last_user_text(), "question")
        log.drop_last_reply()
        self.assertEqual([m.role for m in log.messages], [chat_model.USER])

    def test_coalescer_limits_how_often_text_is_released(self):
        now = {"t": 0.0}
        co = chat_model.PieceCoalescer(0.05, clock=lambda: now["t"])
        self.assertEqual(co.add("a"), "a")           # first goes at once
        now["t"] = 0.01
        self.assertEqual(co.add("b"), "")
        now["t"] = 0.02
        self.assertEqual(co.add("c"), "")
        now["t"] = 0.07
        self.assertEqual(co.add("d"), "bcd")
        co.add("e")
        self.assertEqual(co.flush(), "e")


class MarkdownTests(unittest.TestCase):

    def test_structure_is_rendered(self):
        html, blocks = render("# Title\n\n- one\n- two\n\n1. first\n\n> quoted\n\n| A | B |\n|---|---|\n| 1 | 2 |")
        for fragment in ("Title", "<ul", "<li>one</li>", "<ol", "<table", "<th", "quoted"):
            self.assertIn(fragment, html)
        self.assertEqual(blocks, [])

    def test_code_blocks_are_collected_for_copy_and_highlighted(self):
        html, blocks = render("```python\nif x:\n    print('a')  # note\n```")
        self.assertEqual(blocks, [("python", "if x:\n    print('a')  # note")])
        self.assertIn("nexus-copy:0", html)
        self.assertIn("<b style=", html)           # keyword colouring

    def test_model_text_cannot_inject_markup(self):
        html, _ = render("<script>alert(1)</script> <img src=x onerror=y> **ok**")
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img", html)
        self.assertIn("<b>ok</b>", html)
        self.assertEqual(inline("<b>x</b>"), "&lt;b&gt;x&lt;/b&gt;")

    def test_half_written_text_never_raises(self):
        for partial in ("```py", "```python\nprint(", "| a | b |\n|--", "**bo", "[x](http://", "#", ">"):
            render(partial)

    def test_unfinished_code_block_still_renders_its_text(self):
        html, blocks = render("text\n```js\nconst a")
        self.assertEqual(blocks, [("js", "const a")])

    def test_only_http_links_become_links(self):
        self.assertIn('href="https://a.b"', inline("[x](https://a.b)"))
        self.assertNotIn("href", inline("[x](javascript:alert(1))"))

    def test_highlight_escapes(self):
        self.assertIn("&lt;b&gt;", highlight("<b>", "python"))


class GenerativeUiTests(unittest.TestCase):

    def wrap(self, payload):
        return "Intro\n```nexus-ui\n" + json.dumps(payload) + "\n```\nOutro"

    def test_valid_components_are_returned_clean(self):
        text = self.wrap({"components": [
            {"type": "table", "columns": ["A", "B"], "rows": [["1", 2]]},
            {"type": "chart", "kind": "line", "labels": ["x", "y"],
             "series": [{"name": "s", "values": [1, 2.5]}]},
            {"type": "progress", "label": "Disk", "current": 30, "total": 120},
            {"type": "status", "items": [{"label": "Ollama", "state": "ok"}]},
            {"type": "card", "title": "Hello", "facts": [{"label": "a", "value": "b"}]},
            {"type": "list", "items": ["a", "b"], "ordered": True},
            {"type": "expandable", "title": "More", "body": "text"},
            {"type": "button", "label": "Ask", "action": "ask", "payload": "go on"},
        ]})
        segments = genui.parse_message(text)
        kinds = [k for k, _ in segments]
        self.assertEqual(kinds.count(genui.COMPONENT), 8)
        self.assertEqual(segments[0], (genui.TEXT, "Intro\n"))
        table = segments[1][1]
        self.assertEqual(table["rows"], [["1", "2"]])
        progress = [v for k, v in segments if k == genui.COMPONENT and v["type"] == "progress"][0]
        self.assertAlmostEqual(progress["value"], 25.0)

    def test_unknown_type_is_dropped_and_reported_others_survive(self):
        segments = genui.parse_message(self.wrap({"components": [
            {"type": "run_python", "code": "import os"},
            {"type": "card", "title": "ok"},
        ]}))
        kinds = [k for k, _ in segments]
        self.assertEqual(kinds.count(genui.COMPONENT), 1)
        self.assertIn(genui.NOTICE, kinds)

    def test_invalid_json_falls_back_to_text(self):
        segments = genui.parse_message("```nexus-ui\n{nope\n```")
        self.assertIn(genui.NOTICE, [k for k, _ in segments])
        self.assertTrue(any(k == genui.TEXT and "{nope" in v for k, v in segments))
        self.assertFalse(genui.has_components(segments))

    def test_unfinished_block_is_pending_not_raw_json(self):
        segments = genui.parse_message('Text\n```nexus-ui\n{"type": "card", "ti')
        self.assertEqual(segments[-1][0], genui.PENDING)
        self.assertFalse(any('"type"' in str(v) for k, v in segments if k == genui.TEXT))

    def test_limits_and_bad_values_are_rejected(self):
        bad = [
            {"type": "table", "columns": ["a"], "rows": [["x"]] * (genui.MAX_ROWS + 1)},
            {"type": "table", "columns": ["a"], "rows": [["x", "y"]]},
            {"type": "chart", "labels": ["a", "b"], "series": [{"values": [1]}]},
            {"type": "chart", "labels": ["a"], "series": [{"values": [float("nan")]}]},
            {"type": "chart", "labels": ["a"], "series": [{"values": ["5"]}]},
            {"type": "progress", "label": "x", "total": 0},
            {"type": "status", "items": [{"label": "a", "state": "exploding"}]},
            {"type": "card"},
            {"type": "card", "title": ["not", "text"]},
        ]
        for spec in bad:
            with self.assertRaises(genui.ValidationError, msg=str(spec)[:60]):
                genui.validate_component(spec)

    def test_progress_is_clamped(self):
        self.assertEqual(genui.validate_component(
            {"type": "progress", "label": "x", "value": 500})["value"], 100.0)

    def test_buttons_can_only_use_whitelisted_actions(self):
        for spec in ({"type": "button", "label": "x", "action": "shell", "payload": "rm -rf"},
                     {"type": "button", "label": "x", "action": "open_page", "payload": "../etc"},
                     {"type": "button", "label": "x", "payload": "p"}):
            with self.assertRaises(genui.ValidationError):
                genui.validate_component(spec)
        good = genui.validate_component(
            {"type": "button", "label": "Memory", "action": "open_page", "payload": "Memory"})
        self.assertEqual(good["payload"], "memory")
        self.assertTrue(genui.is_allowed_action("ask", "tell me more"))
        self.assertFalse(genui.is_allowed_action("exec", "x"))
        self.assertFalse(genui.is_allowed_action("open_page", "elsewhere"))

    def test_too_many_components_and_huge_blocks(self):
        many = {"components": [{"type": "card", "title": "t"}] * (genui.MAX_COMPONENTS + 1)}
        self.assertEqual(genui.parse_block(json.dumps(many))[0], [])
        self.assertEqual(genui.parse_block("x" * (genui.MAX_BLOCK_CHARS + 1))[0], [])

    def test_text_is_truncated_not_trusted(self):
        card = genui.validate_component({"type": "card", "title": "t", "body": "x" * 99999})
        self.assertEqual(len(card["body"]), genui.MAX_TEXT)

    def test_registry_is_extensible(self):
        genui.register("note", lambda raw: {"type": "note", "text": genui._text(raw.get("text"), "text", required=True)})
        try:
            self.assertEqual(genui.validate_component({"type": "note", "text": "hi"})["text"], "hi")
        finally:
            genui.REGISTRY.pop("note")

    def test_plain_replies_and_strip(self):
        self.assertEqual(genui.parse_message("just text"), [(genui.TEXT, "just text")])
        self.assertEqual(genui.parse_message(""), [])
        self.assertEqual(genui.strip_components(self.wrap({"type": "card", "title": "t"})), "Intro\n\nOutro")


if __name__ == "__main__":
    unittest.main()
