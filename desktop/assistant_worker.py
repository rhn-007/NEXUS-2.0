"""Run the existing NEXUS assistant away from the Qt UI thread.

The worker lives on its own QThread. Everything slow (loading models, thinking,
speaking, recording and transcribing) happens here; the UI only receives
signals. The assistant itself is not modified: the worker calls its public
methods (process_input, speaker.speak through the assistant, the listener's
push-to-talk recording) and observes Piper playback through the optional
`playback_hook` on the speaker.
"""

import logging
import threading

from PySide6.QtCore import QObject, Signal, Slot

from desktop import startup_checks
from desktop.audio_levels import rms_level, wav_envelope
from desktop.chat_model import PieceCoalescer
from desktop.git_status import read_git_status
from desktop.startup_model import FAILED, OK, RUNNING, WARNING, install_log_capture, remove_log_capture

logger = logging.getLogger(__name__)


class AssistantWorker(QObject):
    ready = Signal()
    response = Signal(str)
    state_changed = Signal(str)
    failed = Signal(str)
    stopped = Signal()

    # Added for the full desktop interface.
    user_text = Signal(str)               # what the microphone heard
    busy_changed = Signal(bool)           # a request is being handled
    recording_changed = Signal(bool)      # push-to-talk recording on / off
    speech_started = Signal(object, float)  # loudness envelope, seconds per step
    speech_ended = Signal()
    task_result = Signal(str)             # "success" | "attention": a tool finished

    # Start-up reporting (real events only).
    startup_event = Signal(str, str, str, object, object)  # level, source, text, stage, state
    init_failed = Signal(str)                               # NexusAssistant could not be built
    check_result = Signal(str, str, str)                    # stage id, status, detail
    target_known = Signal(str, str, bool)                   # Ollama url, model, differs from checked
    checks_done = Signal()
    announced = Signal(bool)                                # True if playback really started

    # Live reply (real pieces from the Ollama stream) and conversations.
    stream_started = Signal()
    stream_text = Signal(str)                               # a short run of new text
    conversations_listed = Signal(object, str)              # [dict], current conversation id
    conversation_loaded = Signal(object, str)               # [stored messages], subtitle

    def __init__(self, checked_target=None):
        super().__init__()
        self.assistant = None
        self._recording = False
        self._busy = False
        self._announced = False
        self._playback_seen = False
        self._pieces = PieceCoalescer(0.05)
        # (base_url, model) the Ollama health checks used.
        self.checked_target = checked_target or ("", "")

    # ------------------------------------------------------------------
    # Start-up
    # ------------------------------------------------------------------

    @Slot()
    def initialize(self):
        """Build the assistant, reporting each real step, then run the checks."""

        if self.assistant is not None:
            self.run_checks()
            self.ready.emit()
            self._start_whisper_loading()
            return

        install_log_capture(self._forward_log)
        try:
            from core.assistant import NexusAssistant
            self.assistant = NexusAssistant()
            self.assistant.speaker.playback_hook = self._on_playback
            self.assistant.result_hook = lambda kind, _message: self.task_result.emit(kind)
        except Exception as error:
            logger.exception("NEXUS could not be initialized")
            self.assistant = None
            self.init_failed.emit(f"{error.__class__.__name__}: {error}")
            return
        finally:
            remove_log_capture()

        self.run_checks()
        self.ready.emit()
        self._start_whisper_loading()

    def _start_whisper_loading(self):
        """Start or retry optional Whisper initialization without blocking Qt."""
        thread = threading.Thread(
            target=self._load_whisper_model,
            name="NEXUS-Whisper-Loader",
            daemon=True
        )
        thread.start()

    def _load_whisper_model(self):
        assistant = self.assistant
        if assistant is None:
            return
        try:
            listener = assistant.input_manager.listener
            self.check_result.emit("whisper_model", RUNNING, "Loading medium.en in background")
            listener.load_model()
            self.check_result.emit("whisper_model", OK, "medium.en loaded")
        except Exception as error:
            logger.exception("Whisper model could not be loaded")
            self.check_result.emit(
                "whisper_model", WARNING,
                f"{error.__class__.__name__}: {error}"
            )

    def _forward_log(self, level, source, text, stage, state):
        self.startup_event.emit(level, source, text, stage, state)

    @Slot()
    def run_checks(self):
        """Checks that need the finished assistant. Each reports what it found."""

        assistant = self.assistant
        if assistant is None:
            return

        self.check_result.emit("speech_files", *self._safe(
            startup_checks.check_speech_files, assistant.speaker))

        try:
            import sounddevice
            query = sounddevice.query_devices
        except Exception as error:
            query = None
            microphone = ("warning", f"sound system unavailable ({error})")
        if query is not None:
            microphone = self._safe(startup_checks.check_microphone, query)
        self.check_result.emit("microphone", *microphone)

        try:
            report = read_git_status()
            self.check_result.emit("git", OK, report.summary())
        except Exception as error:
            self.check_result.emit("git", OK, f"unavailable ({error})")

        url, model, changed = startup_checks.check_target(
            assistant, *self.checked_target)
        self.target_known.emit(url, model, bool(changed))
        self.checks_done.emit()

    @staticmethod
    def _safe(function, *args):
        try:
            return function(*args)
        except Exception as error:
            return FAILED, f"{error.__class__.__name__}: {error}"

    @Slot(str)
    def announce(self, text):
        """Speak the start-up announcement. Only ever once per run."""

        if self._announced or self.assistant is None:
            self.announced.emit(False)
            return

        self._announced = True
        self._playback_seen = False
        try:
            self.assistant.speaker.speak(str(text), quiet=True)
        except Exception as error:
            logger.warning("Start-up announcement failed: %s", error)
        self.announced.emit(self._playback_seen)

    # ------------------------------------------------------------------
    # Typed commands
    # ------------------------------------------------------------------

    @Slot(str)
    def process_command(self, command):
        if self.assistant is None:
            self.failed.emit("NEXUS is still initializing.")
            return
        command = str(command or "").strip()
        if not command:
            return
        self._set_busy(True)
        try:
            self._mark_input_source(voice=False)
            self._run_command(command)
        finally:
            self._set_busy(False)

    def _run_command(self, command):
        try:
            self.state_changed.emit("thinking")
            self._pieces.reset()
            self.stream_started.emit()
            self.assistant.stream_hook = self._on_piece
            result = self.assistant.process_input(command)
            rest = self._pieces.flush()
            if rest:
                self.stream_text.emit(rest)
            self.response.emit(str(result or ""))
            self.state_changed.emit("idle")
        except Exception as error:
            self.state_changed.emit("error")
            self.failed.emit(str(error))
        finally:
            if self.assistant is not None:
                self.assistant.stream_hook = None

    def _on_piece(self, piece):
        """Called on this worker's thread for every real piece Ollama sends."""
        text = self._pieces.add(piece)
        if text:
            self.stream_text.emit(text)

    def request_stop(self):
        """
        Stop the reply being written and any speech. Called directly from the
        UI thread (not queued) because this thread is busy generating.
        """
        assistant = self.assistant
        if assistant is not None:
            assistant.stop_generation()

    @Slot(str)
    def regenerate(self, command):
        """Ask the last question again without showing it to the model twice."""
        if self.assistant is None or self._busy:
            return
        command = str(command or "").strip()
        if not command:
            return
        try:
            self.assistant.conversation.drop_last_exchange_from_context()
        except Exception as error:
            logger.warning("Could not prepare regenerate: %s", error)
        self._set_busy(True)
        try:
            self._mark_input_source(voice=False)
            self._run_command(command)
        finally:
            self._set_busy(False)

    # ------------------------------------------------------------------
    # Conversations (the existing ConversationManager and its database)
    # ------------------------------------------------------------------

    def _conversation(self):
        assistant = self.assistant
        return getattr(assistant, "conversation", None) if assistant is not None else None

    @Slot()
    def new_conversation(self):
        manager = self._conversation()
        if manager is None or self._busy:
            return
        try:
            manager.new_conversation()
            self.conversation_loaded.emit([], "NEW CONVERSATION")
        except Exception as error:
            self.failed.emit(f"Could not start a new conversation: {error}")

    @Slot()
    def list_conversations(self):
        manager = self._conversation()
        if manager is None:
            return
        try:
            self.conversations_listed.emit(manager.list_conversations(), manager.conversation_id)
        except Exception as error:
            self.failed.emit(f"Could not read conversation history: {error}")

    @Slot(str)
    def switch_conversation(self, conversation_id):
        manager = self._conversation()
        if manager is None or self._busy:
            return
        try:
            if conversation_id:
                manager.switch_conversation(conversation_id)
            rows = manager.get_transcript()
            self.conversation_loaded.emit(rows, "CONVERSATION")
        except Exception as error:
            self.failed.emit(f"Could not open that conversation: {error}")

    def _mark_input_source(self, voice):
        manager = getattr(self.assistant, "input_manager", None)
        if manager is not None:
            manager.last_input_was_voice = bool(voice)

    # ------------------------------------------------------------------
    # Push-to-talk
    # ------------------------------------------------------------------

    @Slot()
    def start_listening(self):
        """Begin recording from the microphone (mic button or Space held)."""
        if self.assistant is None or self._recording or self._busy:
            return
        try:
            self.assistant.input_manager.listener.start_recording()
        except Exception as error:
            self.failed.emit(f"Could not start the microphone: {error}")
            return
        self._recording = True
        self.recording_changed.emit(True)

    @Slot()
    def stop_listening(self):
        """Stop recording, transcribe, then handle the text like a typed command."""
        if self.assistant is None or not self._recording:
            return
        self._recording = False
        self.recording_changed.emit(False)
        self._set_busy(True)
        try:
            try:
                text = self.assistant.input_manager.listener.stop_recording()
            except Exception as error:
                self.failed.emit(f"Could not transcribe the recording: {error}")
                return
            text = str(text or "").strip()
            if not text:
                return
            self.user_text.emit(text)
            self._mark_input_source(voice=True)
            self._run_command(text)
        finally:
            self._set_busy(False)

    def mic_level(self):
        """
        Loudness (0..1) of the most recent microphone chunk. Safe to call from
        the UI thread: it only reads the listener's latest recorded chunk
        while holding the listener's own lock.
        """
        if not self._recording or self.assistant is None:
            return 0.0
        listener = self.assistant.input_manager.listener
        try:
            with listener.audio_lock:
                frames = listener.audio_frames
                chunk = frames[-1].copy() if frames else None
        except Exception:
            return 0.0
        return rms_level(chunk)

    # ------------------------------------------------------------------
    # Piper playback
    # ------------------------------------------------------------------

    def _on_playback(self, event, path):
        """Called on this thread by the speaker around each spoken reply."""
        if event == "start":
            self._playback_seen = True
            levels, hop = wav_envelope(path)
            self.speech_started.emit(levels, float(hop))
        else:
            self.speech_ended.emit()

    # ------------------------------------------------------------------
    # Helpers and shutdown
    # ------------------------------------------------------------------

    def _set_busy(self, busy):
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    @Slot()
    def shutdown(self):
        try:
            if self.assistant is not None:
                self.assistant.speaker.playback_hook = None
                self.assistant.shutdown()
                self.assistant = None
        finally:
            self.stopped.emit()
