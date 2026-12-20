"""Start-up state for the NEXUS desktop interface (no Qt).

Holds the list of real start-up operations, what has actually happened to each
one, the live log, and the verdict. The screen only draws this; nothing here
is animated by a timer, and progress only moves when an operation finishes.
"""

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

PENDING = "pending"
RUNNING = "running"
OK = "ok"
WARNING = "warning"
FAILED = "failed"
SKIPPED = "skipped"

DONE_STATES = (OK, WARNING)

# Verdicts
RUNNING_V = "running"
READY = "ready"            # every critical operation succeeded
DEGRADED = "degraded"      # critical parts fine, something optional is not
FAILED_V = "failed"        # a critical part failed

ANNOUNCEMENT = "All systems are online and running. Nexus is ready sir"


@dataclass
class Stage:
    id: str
    label: str
    done_label: str
    critical: bool = True
    group: str = "core"          # core (assistant), ollama, voice, ui
    status: str = PENDING
    detail: str = ""
    started: float = 0.0
    finished: float = 0.0


# The real operations, in the order they happen. The ten core stages are
# reported by NexusAssistant.__init__; the others are reported by desktop checks.
STAGE_SPECS = (
    ("ui", "Initializing desktop interface", "Desktop interface initialized", True, "ui"),
    ("memory", "Loading persistent memory", "Persistent memory loaded", True, "core"),
    ("language", "Loading personal language profile", "Personal language profile loaded", True, "core"),
    ("knowledge", "Initializing knowledge engine", "Knowledge engine initialized", True, "core"),
    ("conversation", "Initializing conversation manager", "Conversation manager initialized", True, "core"),
    ("observer", "Initializing self-observation", "Self-observation initialized", True, "core"),
    ("llm", "Preparing language model client", "Language model client prepared", True, "core"),
    ("voice_input", "Preparing voice input", "Voice input prepared", True, "core"),
    ("speech", "Initializing speech generation", "Speech generation initialized", True, "core"),
    ("tools", "Registering tools and research engine", "Tools and research engine registered", True, "core"),
    ("intent", "Building intent understanding", "Intent understanding built", True, "core"),
    ("ollama_server", "Connecting to Ollama", "Ollama server connected", True, "ollama"),
    ("ollama_model", "Checking installed models", "Configured model is installed", True, "ollama"),
    ("model_ready", "Loading the language model", "Language model loaded and answering", True, "ollama"),
    ("speech_files", "Checking Piper speech engine", "Piper speech engine found", True, "voice"),
    ("microphone", "Checking microphone", "Microphone available", False, "voice"),
    ("git", "Reading Git branch and update status", "Git status read", False, "system"),
    ("whisper_model", "Loading Whisper model", "Whisper model loaded", False, "voice"),
)

CORE_IDS = tuple(spec[0] for spec in STAGE_SPECS if spec[4] == "core")


@dataclass
class LogEntry:
    stamp: str
    level: str
    source: str
    text: str
    kind: str = "log"            # "log" or a stage status


class StartupModel:
    """Thread-safe record of start-up. Methods return True when something changed."""

    MAX_LOG = 800

    def __init__(self):
        self._lock = threading.RLock()
        self.stages = {
            spec[0]: Stage(spec[0], spec[1], spec[2], spec[3], spec[4])
            for spec in STAGE_SPECS
        }
        self.order = [spec[0] for spec in STAGE_SPECS]
        self.log = deque(maxlen=self.MAX_LOG)
        self.assistant_ready = False
        self.ollama_report = None
        self.announced = False
        self.timed_out = False
        self.fatal = ""              # an error no single operation owns
        self.started = time.monotonic()

    # ------------------------------------------------------------------
    # Stage updates
    # ------------------------------------------------------------------

    def _line(self, level, source, text, kind="log"):
        entry = LogEntry(time.strftime("%H:%M:%S"), level, source, text, kind)
        self.log.append(entry)
        return entry

    def begin(self, stage_id, text=None):
        with self._lock:
            stage = self.stages.get(stage_id)
            if stage is None or stage.status in DONE_STATES:
                return None
            stage.status = RUNNING
            stage.detail = ""
            stage.started = time.monotonic()
            return self._line("INFO", "stage", text or stage.label + " ...", RUNNING)

    def finish(self, stage_id, status=OK, detail=""):
        """Record how an operation really ended."""

        with self._lock:
            stage = self.stages.get(stage_id)
            if stage is None:
                return None
            stage.status = status
            stage.detail = detail
            stage.finished = time.monotonic()
            if not stage.started:
                stage.started = stage.finished

            text = stage.done_label if status == OK else stage.label
            if detail:
                text = f"{text}: {detail}" if status != OK else f"{text} ({detail})"

            level = {"ok": "INFO", "warning": "WARNING", "failed": "ERROR"}.get(status, "INFO")
            return self._line(level, "stage", text, status)

    def skip(self, stage_id, detail=""):
        """An operation that could not run because something it needs failed."""

        with self._lock:
            stage = self.stages.get(stage_id)
            if stage is None or stage.status in DONE_STATES:
                return None
            stage.status = SKIPPED
            stage.detail = detail
            return self._line("WARNING", "stage", f"{stage.label}: skipped ({detail})" if detail
                              else f"{stage.label}: skipped", SKIPPED)

    def add_log(self, level, source, text):
        with self._lock:
            return self._line(level, source, text)

    def reset(self, ids):
        """Put operations back to pending (for a retry)."""

        with self._lock:
            for stage_id in ids:
                stage = self.stages.get(stage_id)
                if stage is not None and stage.status in (FAILED, SKIPPED, WARNING, RUNNING):
                    stage.status = PENDING
                    stage.detail = ""
            self.timed_out = False
            self.fatal = ""

    def fail_running(self, error, group="core"):
        """
        The assistant failed to build: the operation that was running is the
        one that failed. Operations that never began are marked as not run.
        Returns the failed stage id, or None.
        """

        with self._lock:
            failed_id = None

            for stage_id in self.order:
                stage = self.stages[stage_id]
                if stage.group != group:
                    continue
                if stage.status == RUNNING and failed_id is None:
                    failed_id = stage_id
                    self.finish(stage_id, FAILED, str(error))
                elif stage.status == PENDING:
                    stage.status = SKIPPED

            if failed_id is None:
                # Failed between two logged operations: blame the first one
                # that has not finished so the error is never lost.
                for stage_id in self.order:
                    stage = self.stages[stage_id]
                    if stage.group == group and stage.status in (SKIPPED, PENDING):
                        stage.status = PENDING
                        failed_id = stage_id
                        self.finish(stage_id, FAILED, str(error))
                        break

            return failed_id

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------

    def counts(self):
        with self._lock:
            total = len(self.stages)
            done = sum(1 for s in self.stages.values() if s.status in DONE_STATES)
            return done, total

    def progress(self):
        """Fraction of operations really completed (0..1). 1.0 only when all are."""

        done, total = self.counts()
        return done / total if total else 0.0

    def running_ids(self):
        with self._lock:
            return [s.id for s in self.stages.values() if s.status == RUNNING]

    def pending_ids(self):
        with self._lock:
            return [s.id for s in self.stages.values() if s.status == PENDING]

    def failed(self):
        with self._lock:
            return [s for s in self.stages.values() if s.status == FAILED]

    def critical_failed(self):
        return [s for s in self.failed() if s.critical]

    def warnings(self):
        with self._lock:
            return [
                s for s in self.stages.values()
                if s.status == WARNING or (s.status == FAILED and not s.critical)
            ]

    def settled(self):
        """True when nothing is running or waiting to run."""

        with self._lock:
            # Whisper is the one background capability that must not gate
            # Home. Other checks retain their existing startup semantics.
            return all(
                s.status in DONE_STATES + (FAILED, SKIPPED)
                for s in self.stages.values() if s.id != "whisper_model"
            )

    def busy(self):
        with self._lock:
            return any(s.status == RUNNING for s in self.stages.values())

    def verdict(self):
        with self._lock:
            if self.critical_failed() or self.fatal:
                return FAILED_V
            if not self.settled():
                return RUNNING_V
            if self.warnings():
                return DEGRADED
            return READY

    def current_label(self):
        with self._lock:
            for stage_id in self.order:
                stage = self.stages[stage_id]
                if stage.status == RUNNING:
                    return stage.label
            return ""

    def failure_summary(self):
        """(title, detail) describing the first critical failure, or None."""

        with self._lock:
            failed = self.critical_failed()
            if not failed:
                if self.fatal:
                    return "NEXUS COULD NOT START", self.fatal
                return None
            stage = failed[0]
            return stage.label.upper() + " FAILED", stage.detail or "No error message was given."

    def log_text(self):
        with self._lock:
            return "\n".join(
                f"{e.stamp}  {e.level:<7}  {e.source}: {e.text}" for e in self.log
            )


def apply_log(model, level, source, text, stage=None, state=None):
    """
    Route one real log record into the model. Records carrying a start-up
    marker (see core/assistant.py) begin or finish that operation; every other
    record is only shown in the log. Returns the entries that were added.
    """

    entries = []

    if stage in model.stages and state == "start":
        entry = model.begin(stage, text)
        if entry is not None:
            entries.append(entry)
    elif stage in model.stages and state == "done":
        entry = model.finish(stage, OK)
        if entry is not None:
            entries.append(entry)
    else:
        entries.append(model.add_log(level, source, text))

    return entries


# ----------------------------------------------------------------------
# System health table
# ----------------------------------------------------------------------

H_INITIALIZING = "INITIALIZING"
H_ONLINE = "ONLINE"
H_OFFLINE = "OFFLINE"
H_WARNING = "WARNING"
H_UNAVAILABLE = "UNAVAILABLE"


def _row_from_stage(stage, ok_text=H_ONLINE, bad_status=H_OFFLINE):
    """Turn one operation's real status into a health status and detail."""

    if stage.status == OK:
        return ok_text, stage.detail
    if stage.status == RUNNING:
        return H_INITIALIZING, "working ..."
    if stage.status == WARNING:
        return H_WARNING, stage.detail
    if stage.status == FAILED:
        return bad_status, stage.detail
    if stage.status == SKIPPED:
        return H_UNAVAILABLE, "not started"
    return H_INITIALIZING, "waiting"


def health_rows(model, model_name=""):
    """
    Rows for the system-health panel: (label, status, detail).

    Every status is derived from what actually happened. The compute placement
    is only shown when Ollama itself reported it for the loaded model.
    """

    st = model.stages
    report = model.ollama_report
    rows = []

    core = [st[i] for i in CORE_IDS]
    if any(s.status == FAILED for s in core):
        failed = next(s for s in core if s.status == FAILED)
        rows.append(("NEXUS APPLICATION", H_OFFLINE, failed.detail or failed.label))
    elif all(s.status == OK for s in core):
        rows.append(("NEXUS APPLICATION", H_ONLINE, "core initialized"))
    else:
        done = sum(1 for s in core if s.status == OK)
        rows.append(("NEXUS APPLICATION", H_INITIALIZING, f"{done} of {len(core)} core systems"))

    status, detail = _row_from_stage(st["ollama_server"])
    rows.append(("OLLAMA SERVER", status, detail))

    name = model_name or (report.model if report else "")
    status, detail = _row_from_stage(st["ollama_model"], bad_status=H_UNAVAILABLE)
    if st["ollama_model"].status == OK:
        detail = f"{name} installed" if name else "installed"
    elif name and st["ollama_model"].status in (PENDING, RUNNING):
        detail = name
    rows.append(("LANGUAGE MODEL", status, detail))

    stage = st["model_ready"]
    if stage.status == OK:
        rows.append(("MODEL STATUS", H_ONLINE, "loaded and answering"))
    elif stage.status == WARNING:
        rows.append(("MODEL STATUS", H_WARNING, stage.detail or "not loaded"))
    elif stage.status == FAILED:
        rows.append(("MODEL STATUS", H_UNAVAILABLE, stage.detail))
    else:
        status, detail = _row_from_stage(stage)
        rows.append(("MODEL STATUS", status, "loading model ..." if status == H_INITIALIZING and stage.status == RUNNING else "not loaded yet"))

    if report is not None and report.loaded and report.placement:
        rows.append(("MODEL PLACEMENT", H_ONLINE, report.placement))
    elif report is not None and report.loaded:
        rows.append(("MODEL PLACEMENT", H_WARNING, "loaded, placement not reported"))
    else:
        rows.append(("MODEL PLACEMENT", H_UNAVAILABLE, "model not loaded"))

    status, detail = _row_from_stage(st["whisper_model"], bad_status=H_UNAVAILABLE)
    if st["whisper_model"].status == OK:
        detail = "medium.en ready"
    elif st["whisper_model"].status in (PENDING, RUNNING):
        detail = "loading in background"
    rows.append(("VOICE RECOGNITION", status, detail))

    speech = st["speech_files"]
    if speech.status == OK:
        rows.append(("SPEECH GENERATION", H_ONLINE, speech.detail or "ready"))
    elif speech.status == FAILED:
        rows.append(("SPEECH GENERATION", H_UNAVAILABLE, speech.detail))
    elif st["speech"].status == FAILED:
        rows.append(("SPEECH GENERATION", H_UNAVAILABLE, st["speech"].detail))
    else:
        status, detail = _row_from_stage(speech)
        rows.append(("SPEECH GENERATION", status, detail))

    mic = st["microphone"]
    status, detail = _row_from_stage(mic, bad_status=H_UNAVAILABLE)
    if mic.status == WARNING:
        status = H_UNAVAILABLE
    rows.append(("MICROPHONE", status, detail))

    git = st["git"]
    if git.status == OK:
        rows.append(("SOFTWARE VERSION", H_ONLINE, git.detail))
    elif git.status == RUNNING:
        rows.append(("SOFTWARE VERSION", H_INITIALIZING, "reading ..."))
    elif git.status == PENDING:
        rows.append(("SOFTWARE VERSION", H_INITIALIZING, "waiting"))
    else:
        rows.append(("SOFTWARE VERSION", H_UNAVAILABLE, git.detail))

    return rows


# ----------------------------------------------------------------------
# Real logging capture
# ----------------------------------------------------------------------

class StartupLogHandler(logging.Handler):
    """
    Passes every log record to `callback(level, source, text, stage, state)`.

    It is added alongside the existing console handlers, never in their place,
    so normal console logging is unchanged. `stage` and `state` are filled in
    when the record carries NEXUS start-up markers (see core/assistant.py).
    """

    def __init__(self, callback):
        super().__init__(level=logging.INFO)
        self.callback = callback

    def emit(self, record):
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                error = record.exc_info[1]
                text += f" ({error.__class__.__name__}: {error})"
            self.callback(
                record.levelname,
                record.name,
                text,
                getattr(record, "nexus_stage", None),
                getattr(record, "nexus_state", None),
            )
        except Exception:
            self.handleError(record)


_active_handler = None
_install_lock = threading.Lock()


def install_log_capture(callback):
    """Start capturing. Safe to call twice: the old handler is replaced, so
    there are never duplicate handlers."""

    global _active_handler

    with _install_lock:
        remove_log_capture()
        _active_handler = StartupLogHandler(callback)
        logging.getLogger().addHandler(_active_handler)

    return _active_handler


def remove_log_capture():
    global _active_handler

    handler = _active_handler
    _active_handler = None

    if handler is not None:
        logging.getLogger().removeHandler(handler)
