"""Background Ollama health check for the start-up screen.

Runs on its own QThread so the interface stays responsive, in the same order
a real request would need things to be true: server reachable, model installed,
model loaded and answering, then where Ollama says the model is running.
Results are reported as signals; nothing is invented.
"""

import logging

from PySide6.QtCore import QObject, Signal, Slot

from desktop import ollama_health
from desktop.startup_model import FAILED, OK, RUNNING, WARNING

logger = logging.getLogger(__name__)


class OllamaHealthWorker(QObject):
    stage_changed = Signal(str, str, str)     # stage id, status, detail
    log_line = Signal(str, str)               # level, text
    report_ready = Signal(object)             # OllamaReport
    finished = Signal()

    @Slot(str, str)
    def run(self, base_url, model):
        try:
            self._run(base_url, model)
        except Exception as error:     # never let a bug here freeze start-up
            logger.exception("Ollama health check crashed")
            self.stage_changed.emit("ollama_server", FAILED,
                                    f"health check error: {error}")
        finally:
            self.finished.emit()

    def _run(self, base_url, model):
        self.stage_changed.emit("ollama_server", RUNNING, "")
        self.log_line.emit("INFO", f"Checking Ollama at {base_url} (model {model})")

        report = ollama_health.probe(base_url, model)
        self.report_ready.emit(report)

        if not report.server_online:
            self.stage_changed.emit("ollama_server", FAILED, report.server_detail)
            self.stage_changed.emit("ollama_model", "skipped", "Ollama is not reachable")
            self.stage_changed.emit("model_ready", "skipped", "Ollama is not reachable")
            return

        self.stage_changed.emit("ollama_server", OK, f"{base_url}, {report.server_detail}")

        self.stage_changed.emit("ollama_model", RUNNING, "")
        if report.error and not report.installed:
            self.stage_changed.emit("ollama_model", FAILED, report.error)
            self.stage_changed.emit("model_ready", "skipped", "installed models unknown")
            return

        if not report.model_installed:
            installed = ", ".join(report.installed) or "none"
            self.stage_changed.emit(
                "ollama_model", FAILED,
                f"model '{model}' is not installed (installed: {installed}). "
                f"Run: ollama pull {model}")
            self.stage_changed.emit("model_ready", "skipped", "model is not installed")
            return

        self.stage_changed.emit("ollama_model", OK, model)

        self.stage_changed.emit("model_ready", RUNNING, "")
        self.log_line.emit("INFO", f"Loading {model} and requesting one token ...")
        ok, seconds, error = ollama_health.warm_up(base_url, model)

        if not ok:
            timed_out = "timed out" in error
            self.stage_changed.emit(
                "model_ready", WARNING if timed_out else FAILED,
                error if not timed_out else f"{error} after {seconds:.0f}s; it may still be loading")
        else:
            self.stage_changed.emit("model_ready", OK, f"answered in {seconds:.1f}s")

        after = ollama_health.probe(base_url, model)
        self.report_ready.emit(after)
        if after.loaded:
            self.log_line.emit(
                "INFO", f"{model} is loaded: {after.placement or 'placement not reported'}")
