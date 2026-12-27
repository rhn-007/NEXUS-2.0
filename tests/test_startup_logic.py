"""Tests for the Qt-free logic behind the NEXUS start-up screen.

They check that progress and health only reflect operations that really
finished, that failures are attributed correctly, and that the Ollama, Git and
hardware checks report what they are told by (mocked) real sources. They say
nothing about how the screen looks or about real hardware.
"""

import logging
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from desktop import git_status, ollama_health, startup_checks
from desktop import startup_model as sm


def finish_all(model, skip=()):
    for stage_id in model.order:
        if stage_id not in skip:
            model.begin(stage_id)
            model.finish(stage_id, sm.OK)


class ProgressTests(unittest.TestCase):

    def test_progress_starts_at_zero_and_moves_only_on_finish(self):
        model = sm.StartupModel()
        self.assertEqual(model.progress(), 0.0)
        model.begin("memory")
        self.assertEqual(model.progress(), 0.0)          # running is not done
        model.finish("memory")
        self.assertAlmostEqual(model.progress(), 1 / len(model.stages))

    def test_full_progress_only_when_everything_is_done(self):
        model = sm.StartupModel()
        finish_all(model, skip=("microphone",))
        self.assertLess(model.progress(), 1.0)
        self.assertEqual(model.verdict(), sm.RUNNING_V)
        model.finish("microphone")
        self.assertEqual(model.progress(), 1.0)
        self.assertEqual(model.verdict(), sm.READY)

    def test_optional_whisper_loading_does_not_block_home_readiness(self):
        model = sm.StartupModel()
        finish_all(model, skip=("whisper_model",))
        model.begin("whisper_model")
        model.finish("whisper_model", sm.RUNNING, "loading in background")
        self.assertEqual(model.verdict(), sm.READY)
        self.assertLess(model.progress(), 1.0)

    def test_optional_whisper_failure_degrades_without_critical_failure(self):
        model = sm.StartupModel()
        finish_all(model)
        model.finish("whisper_model", sm.WARNING, "model unavailable")
        self.assertEqual(model.verdict(), sm.DEGRADED)
        self.assertFalse(model.critical_failed())

    def test_warning_counts_as_done_but_verdict_is_degraded(self):
        model = sm.StartupModel()
        finish_all(model, skip=("microphone",))
        model.finish("microphone", sm.WARNING, "no input device")
        self.assertEqual(model.progress(), 1.0)
        self.assertEqual(model.verdict(), sm.DEGRADED)

    def test_critical_failure_is_failed_verdict(self):
        model = sm.StartupModel()
        finish_all(model, skip=("ollama_server",))
        model.finish("ollama_server", sm.FAILED, "connection refused")
        self.assertEqual(model.verdict(), sm.FAILED_V)
        title, detail = model.failure_summary()
        self.assertIn("OLLAMA", title)
        self.assertEqual(detail, "connection refused")

    def test_failure_is_not_ready_even_if_everything_else_finished(self):
        model = sm.StartupModel()
        finish_all(model)
        model.finish("speech_files", sm.FAILED, "Piper missing")
        self.assertNotEqual(model.verdict(), sm.READY)
        self.assertLess(model.progress(), 1.0)

    def test_announcement_text_is_exact(self):
        self.assertEqual(
            sm.ANNOUNCEMENT,
            "All systems are online and running. Nexus is ready sir"
        )


class FailureAttributionTests(unittest.TestCase):

    def test_running_stage_gets_the_blame_and_later_ones_are_skipped(self):
        model = sm.StartupModel()
        model.begin("memory"); model.finish("memory")
        model.begin("language")
        failed = model.fail_running("database is locked")
        self.assertEqual(failed, "language")
        self.assertEqual(model.stages["language"].status, sm.FAILED)
        self.assertEqual(model.stages["knowledge"].status, sm.SKIPPED)
        self.assertEqual(model.stages["memory"].status, sm.OK)
        # Other groups are untouched.
        self.assertEqual(model.stages["ollama_server"].status, sm.PENDING)

    def test_error_is_never_lost_when_nothing_was_running(self):
        model = sm.StartupModel()
        failed = model.fail_running("boom")
        self.assertIsNotNone(failed)
        self.assertEqual(model.stages[failed].detail, "boom")
        self.assertEqual(model.verdict(), sm.FAILED_V)

    def test_reset_returns_failed_to_pending_for_retry(self):
        model = sm.StartupModel()
        model.begin("llm")
        model.fail_running("x")
        model.reset(["llm", "voice_input"])
        self.assertEqual(model.stages["llm"].status, sm.PENDING)
        self.assertEqual(model.stages["voice_input"].status, sm.PENDING)

    def test_skip_does_not_overwrite_completed_work(self):
        model = sm.StartupModel()
        model.finish("ollama_server", sm.OK)
        self.assertIsNone(model.skip("ollama_server", "late"))
        self.assertEqual(model.stages["ollama_server"].status, sm.OK)


class LogRoutingTests(unittest.TestCase):

    def test_all_core_initialization_stages_emit_tracker_events(self):
        from core import assistant as core_assistant

        model = sm.StartupModel()
        with mock.patch.object(core_assistant.logger, "info") as log_info:
            for stage_id in sm.CORE_IDS:
                core_assistant._startup_stage(stage_id, "start", f"{stage_id} starting")
                core_assistant._startup_stage(stage_id, "done", f"{stage_id} ready")

            self.assertEqual(log_info.call_count, len(sm.CORE_IDS) * 2)
            for call in log_info.call_args_list:
                message = call.args[0]
                extra = call.kwargs["extra"]
                sm.apply_log(
                    model, "INFO", "core.assistant", message,
                    extra["nexus_stage"], extra["nexus_state"]
                )

        self.assertTrue(all(model.stages[stage_id].status == sm.OK
                            for stage_id in sm.CORE_IDS))

    def test_stage_markers_drive_the_model(self):
        model = sm.StartupModel()
        sm.apply_log(model, "INFO", "core.assistant", "Loading persistent memory...", "memory", "start")
        self.assertEqual(model.stages["memory"].status, sm.RUNNING)
        sm.apply_log(model, "INFO", "core.assistant", "Persistent memory loaded.", "memory", "done")
        self.assertEqual(model.stages["memory"].status, sm.OK)

    def test_plain_records_only_go_to_the_log(self):
        model = sm.StartupModel()
        sm.apply_log(model, "WARNING", "memory.db", "slow disk", None, None)
        self.assertEqual(model.progress(), 0.0)
        self.assertIn("slow disk", model.log_text())

    def test_unknown_stage_is_just_a_log_line(self):
        model = sm.StartupModel()
        entries = sm.apply_log(model, "INFO", "x", "hello", "nonsense", "start")
        self.assertEqual(len(entries), 1)
        self.assertEqual(model.progress(), 0.0)

    def test_log_capture_has_no_duplicate_handlers_and_is_removed(self):
        root = logging.getLogger()
        before = len(root.handlers)
        seen = []
        sm.install_log_capture(lambda *a: seen.append(a))
        sm.install_log_capture(lambda *a: seen.append(a))     # replaces, not adds
        self.assertEqual(len(root.handlers), before + 1)

        logger = logging.getLogger("startup_test")
        logger.setLevel(logging.INFO)
        logger.info("hi", extra={"nexus_stage": "memory", "nexus_state": "start"})
        sm.remove_log_capture()
        logger.info("after removal")

        self.assertEqual(len(root.handlers), before)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][2:], ("hi", "memory", "start"))


class HealthRowTests(unittest.TestCase):

    def rows(self, model, name="qwen2.5:3b"):
        return {label: (status, detail) for label, status, detail in sm.health_rows(model, name)}

    def test_everything_waiting_is_initializing_not_online(self):
        rows = self.rows(sm.StartupModel())
        self.assertEqual(rows["NEXUS APPLICATION"][0], sm.H_INITIALIZING)
        self.assertEqual(rows["OLLAMA SERVER"][0], sm.H_INITIALIZING)
        self.assertEqual(rows["MODEL PLACEMENT"][0], sm.H_UNAVAILABLE)

    def test_gpu_is_never_claimed_without_ollama_saying_so(self):
        model = sm.StartupModel()
        model.ollama_report = ollama_health.OllamaReport(loaded=True, placement="")
        rows = self.rows(model)
        self.assertEqual(rows["MODEL PLACEMENT"][0], sm.H_WARNING)
        self.assertNotIn("GPU", rows["MODEL PLACEMENT"][1])

    def test_placement_text_comes_from_the_report(self):
        model = sm.StartupModel()
        model.ollama_report = ollama_health.OllamaReport(loaded=True, placement="100% CPU")
        self.assertEqual(self.rows(model)["MODEL PLACEMENT"], (sm.H_ONLINE, "100% CPU"))

    def test_offline_server_and_missing_model(self):
        model = sm.StartupModel()
        model.finish("ollama_server", sm.FAILED, "connection refused")
        model.finish("ollama_model", sm.FAILED, "not installed")
        rows = self.rows(model)
        self.assertEqual(rows["OLLAMA SERVER"][0], sm.H_OFFLINE)
        self.assertEqual(rows["LANGUAGE MODEL"][0], sm.H_UNAVAILABLE)

    def test_microphone_warning_is_unavailable(self):
        model = sm.StartupModel()
        model.finish("microphone", sm.WARNING, "no input device")
        self.assertEqual(self.rows(model)["MICROPHONE"][0], sm.H_UNAVAILABLE)

    def test_all_online_when_all_ok(self):
        model = sm.StartupModel()
        finish_all(model)
        model.ollama_report = ollama_health.OllamaReport(loaded=True, placement="100% CPU")
        rows = self.rows(model)
        for label in ("NEXUS APPLICATION", "OLLAMA SERVER", "LANGUAGE MODEL",
                      "MODEL STATUS", "MODEL PLACEMENT", "VOICE RECOGNITION",
                      "SPEECH GENERATION", "MICROPHONE"):
            self.assertEqual(rows[label][0], sm.H_ONLINE, label)


def reply(payload=None, status=200, error=None):
    response = mock.Mock()
    response.ok = status < 400
    response.status_code = status
    response.json.return_value = payload if payload is not None else {}
    response.text = ""
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError(str(status))
    return response


class OllamaHealthTests(unittest.TestCase):

    def test_base_url_from_chat_url(self):
        self.assertEqual(ollama_health.base_url_of("http://localhost:11434/api/chat"),
                         "http://localhost:11434")

    def test_model_names_match_with_latest_tag(self):
        self.assertTrue(ollama_health.same_model("llama3", "llama3:latest"))
        self.assertFalse(ollama_health.same_model("qwen2.5:3b", "qwen2.5:7b"))

    def test_configured_target_comes_from_the_real_client(self):
        url, model = ollama_health.configured_target()
        self.assertTrue(url.startswith("http"))
        self.assertTrue(model)

    def test_server_offline(self):
        with mock.patch("requests.get", side_effect=requests.exceptions.ConnectionError()):
            report = ollama_health.probe("http://x:1", "m")
        self.assertEqual(report.server, ollama_health.OFFLINE)
        self.assertIn("not running", report.server_detail)
        self.assertFalse(report.loaded)

    def test_model_missing(self):
        def get(url, timeout):
            if url.endswith("/api/version"):
                return reply({"version": "0.5"})
            return reply({"models": [{"name": "other:7b"}]})
        with mock.patch("requests.get", side_effect=get):
            report = ollama_health.probe("http://x:1", "qwen2.5:3b")
        self.assertTrue(report.server_online)
        self.assertFalse(report.model_installed)
        self.assertEqual(report.installed, ["other:7b"])

    def test_loaded_model_reports_placement_from_ps(self):
        def get(url, timeout):
            if url.endswith("/api/version"):
                return reply({"version": "0.5"})
            if url.endswith("/api/tags"):
                return reply({"models": [{"name": "qwen2.5:3b"}]})
            return reply({"models": [{"name": "qwen2.5:3b", "size": 4_000_000_000,
                                      "size_vram": 4_000_000_000}]})
        with mock.patch("requests.get", side_effect=get):
            report = ollama_health.probe("http://x:1", "qwen2.5:3b")
        self.assertTrue(report.model_installed)
        self.assertTrue(report.loaded)
        self.assertIn("GPU", report.placement.upper())

    def test_installed_but_not_loaded(self):
        def get(url, timeout):
            if url.endswith("/api/version"):
                return reply({"version": "0.5"})
            if url.endswith("/api/tags"):
                return reply({"models": [{"name": "qwen2.5:3b"}]})
            return reply({"models": []})
        with mock.patch("requests.get", side_effect=get):
            report = ollama_health.probe("http://x:1", "qwen2.5:3b")
        self.assertTrue(report.model_installed)
        self.assertFalse(report.loaded)
        self.assertEqual(report.placement, "")

    def test_warm_up_success_failure_and_timeout(self):
        with mock.patch("requests.post", return_value=reply({"message": {"content": "k"}})) as post:
            ok, seconds, error = ollama_health.warm_up("http://x:1", "m", timeout=5)
        self.assertTrue(ok)
        self.assertEqual(post.call_args.kwargs["json"]["options"]["num_predict"], 1)
        self.assertIn("keep_alive", post.call_args.kwargs["json"])

        bad = reply({"error": "model not found"}, status=404)
        with mock.patch("requests.post", return_value=bad):
            ok, _, error = ollama_health.warm_up("http://x:1", "m", timeout=5)
        self.assertFalse(ok)
        self.assertIn("404", error)

        with mock.patch("requests.post", side_effect=requests.exceptions.Timeout()):
            ok, _, error = ollama_health.warm_up("http://x:1", "m", timeout=5)
        self.assertFalse(ok)
        self.assertIn("timed out", error)


class GitStatusTests(unittest.TestCase):

    def runner(self, answers):
        def run(args, cwd, timeout=0):
            key = " ".join(args)
            value = answers.get(key)
            if isinstance(value, Exception):
                raise value
            if value is None:
                raise RuntimeError("no such thing")
            return value
        return run

    def test_branch_ahead_behind_and_dirty(self):
        run = self.runner({
            "rev-parse --is-inside-work-tree": "true",
            "rev-parse --abbrev-ref HEAD": "feature/x",
            "rev-parse --short HEAD": "abc1234",
            "rev-parse --abbrev-ref --symbolic-full-name @{u}": "origin/feature/x",
            "rev-list --left-right --count HEAD...@{u}": "2\t5",
            "status --porcelain": " M a.py\n?? b.py",
        })
        report = git_status.read_git_status(".", runner=run)
        self.assertEqual((report.branch, report.ahead, report.behind, report.dirty),
                         ("feature/x", 2, 5, 2))
        text = report.summary()
        self.assertIn("5 behind", text)
        self.assertIn("as of last fetch", text)

    def test_git_missing_and_not_a_repo_do_not_raise(self):
        report = git_status.read_git_status(".", runner=self.runner(
            {"rev-parse --is-inside-work-tree": FileNotFoundError()}))
        self.assertFalse(report.available)
        self.assertIn("not installed", report.summary())

        report = git_status.read_git_status(".", runner=self.runner({}))
        self.assertFalse(report.available)

    def test_timeout_does_not_raise(self):
        report = git_status.read_git_status(".", runner=self.runner(
            {"rev-parse --is-inside-work-tree": subprocess.TimeoutExpired("git", 1)}))
        self.assertIn("in time", report.summary())

    def test_no_upstream(self):
        run = self.runner({
            "rev-parse --is-inside-work-tree": "true",
            "rev-parse --abbrev-ref HEAD": "main",
            "rev-parse --short HEAD": "abc",
            "status --porcelain": "",
        })
        self.assertIn("no upstream", git_status.read_git_status(".", runner=run).summary())


class HardwareCheckTests(unittest.TestCase):

    def test_speech_files_missing_and_present(self):
        import tempfile, pathlib
        speaker = SimpleNamespace(piper=pathlib.Path("nope/piper.exe"),
                                  model=pathlib.Path("nope/voice.onnx"))
        status, detail = startup_checks.check_speech_files(speaker)
        self.assertEqual(status, sm.FAILED)
        self.assertIn("Piper program not found", detail)

        with tempfile.TemporaryDirectory() as folder:
            piper = pathlib.Path(folder, "piper.exe"); piper.write_text("x")
            voice = pathlib.Path(folder, "v.onnx"); voice.write_text("x")
            status, detail = startup_checks.check_speech_files(
                SimpleNamespace(piper=piper, model=voice))
        self.assertEqual((status, detail), (sm.OK, "v.onnx"))

    def test_microphone(self):
        self.assertEqual(
            startup_checks.check_microphone(lambda kind: {"name": "Headset"}),
            (sm.OK, "Headset"))

        def none(kind):
            raise RuntimeError("No Default Input Device Available")
        status, detail = startup_checks.check_microphone(none)
        self.assertEqual(status, sm.WARNING)
        self.assertIn("No Default Input", detail)

    def test_target_comparison(self):
        assistant = SimpleNamespace(llm=SimpleNamespace(
            url="http://localhost:11434/api/chat", model="qwen2.5:3b"))
        _, _, changed = startup_checks.check_target(
            assistant, "http://localhost:11434", "qwen2.5:3b")
        self.assertFalse(changed)

        assistant.llm.model = "llama3"
        _, model, changed = startup_checks.check_target(
            assistant, "http://localhost:11434", "qwen2.5:3b")
        self.assertTrue(changed)
        self.assertEqual(model, "llama3")


class DarkTransitionTests(unittest.TestCase):
    """
    Static checks for the white-screen fix. They read the source and the
    colour table; they cannot show what Windows actually paints, so the
    transition still has to be watched by eye.
    """

    @staticmethod
    def source(name):
        import pathlib
        return pathlib.Path(__file__).resolve().parent.parent.joinpath(
            "desktop", name).read_text(encoding="utf-8")

    def test_every_paintable_role_is_dark(self):
        from desktop import palette_data

        for role in ("Window", "Base", "AlternateBase", "Button"):
            red, green, blue = palette_data.DARK_ROLES[role]
            self.assertLess(max(red, green, blue), 40, role)

    def test_palette_background_matches_the_hud_backdrop(self):
        from desktop import palette_data

        self.assertEqual(palette_data.DARK_ROLES["Window"], palette_data.BACKGROUND)
        self.assertIn("from desktop.palette_data import BACKGROUND", self.source("theme.py"))

    def test_style_sheet_paints_main_window_and_stack_dark(self):
        theme = self.source("theme.py")
        self.assertIn("QMainWindow, QStackedWidget { background: #040609; }", theme)

    def test_palette_is_applied_before_any_window_exists(self):
        main = self.source("main.py")
        self.assertLess(main.index("apply_dark_palette(app)"), main.index("NexusWindow()"))

    def test_window_and_stack_are_dark_and_autofill(self):
        window = self.source("window.py")
        self.assertIn("apply_dark_palette(self)", window)
        self.assertIn("apply_dark_palette(self.stack)", window)
        self.assertEqual(window.count("setAutoFillBackground(True)"), 2)

    def test_every_transition_goes_through_enter_home(self):
        """Normal, Continue Anyway and announcement-timeout all use one path."""

        window = self.source("window.py")
        self.assertEqual(window.count("self.stack.setCurrentIndex(1)"), 1)
        for caller in ("def _continue_anyway", "def _on_announced", "_announce_timer.timeout.connect(self._enter_home)"):
            self.assertIn(caller, window)
        self.assertIn("self._enter_home", window)


if __name__ == "__main__":
    unittest.main()
