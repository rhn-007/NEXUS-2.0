import os
import tempfile
import unittest
from types import SimpleNamespace

from core.task_manager import TaskManager


class TaskManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "tasks.db")
        self.manager = TaskManager(self.path)

    def tearDown(self):
        self.manager.close()
        self.temp.cleanup()

    def make_steps(self):
        return [
            SimpleNamespace(action="open_app", value="notepad", command="open notepad"),
            SimpleNamespace(action="research", value="robotics", command="research robotics")
        ]

    def test_task_and_steps_are_created_in_order(self):
        task_id = self.manager.create_task("open notepad then research robotics", self.make_steps())
        task = self.manager.get_task(task_id)
        self.assertEqual(task["status"], "queued")
        self.assertEqual([step["action"] for step in task["steps"]], ["open_app", "research"])
        self.assertEqual([step["status"] for step in task["steps"]], ["pending", "pending"])

    def test_step_progress_and_completion_are_persistent(self):
        task_id = self.manager.create_task("two steps", self.make_steps())
        self.assertTrue(self.manager.start_step(task_id, 0))
        self.assertTrue(self.manager.finish_step(task_id, 0, "completed", "Opened Notepad"))
        self.assertTrue(self.manager.start_step(task_id, 1))
        self.assertTrue(self.manager.finish_step(task_id, 1, "completed", "Research complete"))
        self.assertTrue(self.manager.complete_task(task_id, "Finished both steps"))
        task = self.manager.get_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual([step["status"] for step in task["steps"]], ["completed", "completed"])

    def test_failure_skips_later_steps(self):
        task_id = self.manager.create_task("two steps", self.make_steps())
        self.manager.start_step(task_id, 0)
        self.manager.finish_step(task_id, 0, "failed", "Could not open app")
        self.manager.skip_remaining(task_id, 0)
        self.manager.set_task_status(task_id, "failed", "Task stopped after a failed step")
        task = self.manager.get_task(task_id)
        self.assertEqual(task["status"], "failed")
        self.assertEqual([step["status"] for step in task["steps"]], ["failed", "skipped"])

    def test_task_history_survives_reopening_database(self):
        task_id = self.manager.create_task("two steps", self.make_steps())
        self.manager.close()
        self.manager = TaskManager(self.path)
        self.assertIsNotNone(self.manager.get_task(task_id))

    def test_task_status_questions_are_answered_locally(self):
        task_id = self.manager.create_task("open notepad then research robotics", self.make_steps())
        self.assertIn("open notepad then research robotics", self.manager.answer("show active tasks"))
        self.manager.set_task_status(task_id, "completed", "Finished both steps")
        self.assertIn("Finished both steps", self.manager.answer("show task history"))

    def test_unrelated_messages_are_not_claimed_as_task_queries(self):
        self.assertIsNone(self.manager.answer("tell me about robotics"))

    def test_agent_steps_can_be_appended_in_order(self):
        task_id = self.manager.create_task(
            "agent task",
            [SimpleNamespace(action="tool:browser", value="{}", command="open page")]
        )
        long_value = "x" * 800
        long_command = ("research " + ("topic " * 150)).strip()
        position = self.manager.add_step(
            task_id,
            SimpleNamespace(
                action="tool:research",
                value=long_value,
                command=long_command,
            )
        )
        self.assertEqual(position, 1)
        task = self.manager.get_task(task_id)
        self.assertEqual([step["action"] for step in task["steps"]],
                         ["tool:browser", "tool:research"])
        self.assertEqual(len(task["steps"][1]["value"]), 800)
        self.assertEqual(task["steps"][1]["command"], long_command)

    def test_only_untouched_queued_tasks_are_resumable(self):
        task_id = self.manager.create_task(
            "untouched",
            [SimpleNamespace(action="tool:echo", value="{}", command="echo")],
        )
        resumable = self.manager.get_resumable_tasks()
        self.assertEqual([task["task_id"] for task in resumable], [task_id])
        self.manager.start_step(task_id, 0)
        self.assertEqual(self.manager.get_resumable_tasks(), [])

    def test_agent_traces_are_persisted_without_meeting_codes(self):
        task_id = self.manager.create_task("agent task", self.make_steps())
        trace_id = self.manager.record_trace(
            task_id=task_id,
            turn=1,
            tool_name="research",
            status="completed",
            duration_ms=125.5,
            verified=False,
            summary="Finished meeting abc-defg-hij"
        )
        traces = self.manager.get_agent_traces(task_id)
        self.assertGreater(trace_id, 0)
        self.assertEqual(len(traces), 1)
        self.assertEqual(traces[0]["verified"], 0)
        self.assertNotIn("abc-defg-hij", traces[0]["summary"])

    def test_cancellation_prevents_pending_steps_from_starting(self):
        task_id = self.manager.create_task("two steps", self.make_steps())
        self.assertTrue(self.manager.start_step(task_id, 0))
        self.assertTrue(self.manager.cancel_task(task_id))
        self.assertTrue(self.manager.is_cancelled(task_id))
        task = self.manager.get_task(task_id)
        self.assertEqual(task["status"], "cancelled")
        self.assertEqual(task["steps"][1]["status"], "skipped")
        self.assertFalse(self.manager.start_step(task_id, 1))
        self.assertFalse(self.manager.complete_task(task_id, "late completion"))
        self.assertEqual(self.manager.get_task(task_id)["status"], "cancelled")

    def test_interrupted_running_task_is_not_replayed(self):
        task_id = self.manager.create_task("two steps", self.make_steps())
        self.assertTrue(self.manager.start_step(task_id, 0))
        recovered = self.manager.recover_interrupted_tasks()
        task = self.manager.get_task(task_id)
        self.assertEqual(recovered, 1)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["steps"][0]["status"], "failed")
        self.assertEqual(task["steps"][1]["status"], "skipped")
        self.assertIn("Not automatically retried", task["result"])

    def test_interrupted_between_steps_is_also_recovered(self):
        task_id = self.manager.create_task("two steps", self.make_steps())
        self.assertTrue(self.manager.start_step(task_id, 0))
        self.assertTrue(self.manager.finish_step(task_id, 0, "completed", "First step done"))
        self.assertEqual(self.manager.get_task(task_id)["status"], "running")
        recovered = self.manager.recover_interrupted_tasks()
        task = self.manager.get_task(task_id)
        self.assertEqual(recovered, 1)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["steps"][0]["status"], "completed")
        self.assertEqual(task["steps"][1]["status"], "skipped")

    def test_meeting_codes_are_redacted(self):
        task_id = self.manager.create_task(
            "join abc-defg-hij",
            [SimpleNamespace(action="join_meeting", value="abc-defg-hij",
                              command="join meeting abc-defg-hij")]
        )
        task = self.manager.get_task(task_id)
        self.assertNotIn("abc-defg-hij", str(task))
        self.assertIn("[meeting code]", str(task))


if __name__ == "__main__":
    unittest.main()
