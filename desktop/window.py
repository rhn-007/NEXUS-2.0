"""NEXUS fullscreen command-centre window.

Owns the pages, the navigation, the command bar, the floating companion and the
two background workers (the assistant and the PC statistics). It only displays
what NEXUS really reports: the activity label from ui.status, the push-to-talk
recording state, Piper playback and real PC statistics.
"""

import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QPropertyAnimation,
    QSettings,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
)

from desktop import data_access, ollama_health, startup_model, system_stats
from desktop.assistant_worker import AssistantWorker
from desktop.audio_levels import envelope_at
from desktop.companion import CompanionWindow
from desktop.hud_widgets import CommandBar, HudBackground, NavRail
from desktop.pages import (
    AssistantPage,
    HomePage,
    MemoryPage,
    ResearchPage,
    SettingsPage,
)
from desktop.startup_screen import StartupScreen
from desktop.startup_worker import OllamaHealthWorker
from desktop.stats_worker import StatsWorker
from desktop.status_logic import describe_state, mic_status, state_from_status
from desktop.theme import STYLE_SHEET, apply_dark_palette, make_font, mono_font
from ui.status import get_status

PAGE_ORDER = ("HOME", "ASSISTANT", "RESEARCH", "MEMORY", "SETTINGS")
QUALITIES = ("low", "balanced", "high")
COMPANION_MODES = ("minimised", "always", "off")
ERROR_SECONDS = 6.0
ATTENTION_SECONDS = 4.0
SOFT_TIMEOUT_MS = 90_000        # say plainly that start-up is slow
HARD_TIMEOUT_MS = 300_000       # give up on operations that never answered
ANNOUNCE_FALLBACK_MS = 15_000   # never wait forever for the spoken line
FADE_MS = 650


class NexusWindow(QMainWindow):
    command_requested = Signal(str)
    listen_start_requested = Signal()
    listen_stop_requested = Signal()
    shutdown_requested = Signal()
    stats_stop_requested = Signal()

    # Start-up
    init_requested = Signal()
    health_requested = Signal(str, str)
    announce_requested = Signal(str)

    # Assistant controls
    regenerate_to_worker = Signal(str)
    new_conversation_requested = Signal()
    list_conversations_requested = Signal()
    switch_conversation_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("NEXUS")
        self.setMinimumSize(1100, 720)
        self.setStyleSheet(STYLE_SHEET)
        apply_dark_palette(self)
        self.setAutoFillBackground(True)

        self._settings = QSettings("NEXUS", "NexusDesktop")
        quality = self._choice("orb_quality", "balanced", QUALITIES)
        self._companion_mode = self._choice("companion_mode", "minimised", COMPANION_MODES)

        # Real state, updated only from worker signals and ui.status.
        self._ready = False
        self._start_failed = False
        self._busy = False
        self._recording = False
        self._speaking = False
        self._talk_held = False
        self._error_until = 0.0
        self._attention_until = 0.0
        self._state = "idle"
        self._speech_levels = None
        self._speech_hop = 0.03
        self._speech_t0 = 0.0
        self._stats = {}
        self._fact_count = None
        self._last_page = "HOME"

        # Start-up: real state only (see startup_model).
        self._startup_done = False
        self._startup_model = startup_model.StartupModel()
        ui_started = self._startup_model.begin("ui")
        self._announce_requested = False
        self._target = ollama_health.configured_target()   # (base url, model) from OllamaClient
        self._banner_kind = ""

        self._build_ui(quality)
        self._build_companion()
        self._start_workers()
        self._start_timers()

        QShortcut(QKeySequence("Escape"), self, activated=self._escape)
        QShortcut(QKeySequence("F11"), self, activated=self._toggle_fullscreen)

        self._apply_state("idle")
        self._refresh_readouts()

        self._push_startup(ui_started, self._startup_model.finish("ui"))

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def _choice(self, key, default, allowed):
        value = str(self._settings.value(key, default))
        return value if value in allowed else default

    def _model_name(self):
        """The model NEXUS really uses: the live client's, else the configured one."""

        try:
            return str(self.worker.assistant.llm.model)
        except Exception:
            return self._target[1]

    def _build_ui(self, quality):
        root = HudBackground()
        self.main_root = root

        # Start-up is a separate full-screen workspace; the command centre is
        # built underneath it and becomes visible when the real checks finish.
        self.startup = StartupScreen(quality)
        self.stack = QStackedWidget()
        apply_dark_palette(self.stack)
        self.stack.setAutoFillBackground(True)
        self.stack.addWidget(self.startup)
        self.stack.addWidget(root)
        self.setCentralWidget(self.stack)
        self.startup.retry_requested.connect(self._retry_startup)
        self.startup.continue_requested.connect(self._continue_anyway)
        self.startup.keep_waiting_requested.connect(self._keep_waiting)
        self.startup.quit_requested.connect(self.close)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(34, 24, 34, 22)
        outer.setSpacing(16)

        # Top command header: identity, live system state and machine readouts.
        topbar = QHBoxLayout()
        topbar.setContentsMargins(10, 2, 10, 10)
        topbar.setSpacing(18)

        identity = QVBoxLayout()
        identity.setSpacing(2)
        eyebrow = QLabel("NEXUS  /  COMMAND ENVIRONMENT")
        eyebrow.setFont(mono_font(9, True, 1.6))
        eyebrow.setStyleSheet("color: rgb(177, 124, 66);")
        identity.addWidget(eyebrow)
        self.system_status = QLabel("SYSTEM INITIALIZING")
        self.system_status.setFont(make_font(15, True, 2.4))
        self.system_status.setStyleSheet("color: rgb(255, 205, 120);")
        identity.addWidget(self.system_status)
        topbar.addLayout(identity)
        topbar.addStretch(1)

        self.indicators = QLabel("")
        self.indicators.setFont(mono_font(10, False, 1.1))
        self.indicators.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.indicators.setStyleSheet(
            "color: rgb(190, 155, 108); padding: 8px 14px;"
            "border: 1px solid rgba(255, 163, 58, 45);"
            "border-radius: 8px; background: rgba(8, 10, 13, 180);")
        topbar.addWidget(self.indicators)
        outer.addLayout(topbar)

        # Thin instrument line separates system telemetry from the workspace.
        rule = QLabel("")
        rule.setFixedHeight(1)
        rule.setStyleSheet("background: rgba(255, 163, 58, 58);")
        outer.addWidget(rule)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(18)

        self.nav = NavRail()
        self.nav.selected.connect(self._select_page)
        body.addWidget(self.nav, 0, Qt.AlignmentFlag.AlignVCenter)

        self.pages = QStackedWidget()
        self.pages.setObjectName("workspaceStack")
        self.pages.setStyleSheet(
            "QStackedWidget#workspaceStack { background: transparent; border: none; }")
        self.home_page = HomePage(quality)
        self.assistant_page = AssistantPage()
        self.assistant_page.regenerate_requested.connect(self._regenerate)
        self.assistant_page.new_chat_requested.connect(self._new_conversation)
        self.assistant_page.history_requested.connect(self.list_conversations_requested.emit)
        self.assistant_page.conversation_chosen.connect(self._switch_conversation)
        self.assistant_page.action_requested.connect(self._on_page_action)
        self.research_page = ResearchPage()
        self.memory_page = MemoryPage()
        self.settings_page = SettingsPage(quality, self._companion_mode)
        for page in (self.home_page, self.assistant_page, self.research_page,
                     self.memory_page, self.settings_page):
            self.pages.addWidget(page)
        body.addWidget(self.pages, 1)
        outer.addLayout(body, 1)

        # Persistent interaction surface, independent of the selected workspace.
        command_shell = QHBoxLayout()
        command_shell.setContentsMargins(0, 0, 0, 0)
        command_shell.addStretch(1)
        self.command_bar = CommandBar()
        self.command_bar.setMaximumWidth(1180)
        command_shell.addWidget(self.command_bar, 10)
        command_shell.addStretch(1)
        outer.addLayout(command_shell)

        self.command_bar.submitted.connect(self._submit)
        self.command_bar.stop_requested.connect(self._stop_generation)
        self.command_bar.mic_pressed.connect(self._begin_talk)
        self.command_bar.mic_released.connect(self._end_talk)
        self.command_bar.input.installEventFilter(self)
        self.research_page.research_requested.connect(self._submit)
        self.settings_page.quality_changed.connect(self._on_quality_changed)
        self.settings_page.companion_changed.connect(self._on_companion_changed)
        self.settings_page.fullscreen_requested.connect(self._toggle_fullscreen)

        self.settings_page.set_info("LANGUAGE MODEL", self._target[1])
        self.settings_page.set_info("DATABASE", data_access.database_path())
        self.settings_page.set_info("VOICE MODEL", "--")

    def _build_companion(self):
        self.companion = CompanionWindow()
        self.companion.restore_requested.connect(self.restore_from_companion)

    def _start_workers(self):
        self.worker_thread = QThread(self)
        self.worker = AssistantWorker(self._target)
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.initialize)
        self.init_requested.connect(self.worker.initialize)
        self.announce_requested.connect(self.worker.announce)
        self.worker.startup_event.connect(self._on_startup_event)
        self.worker.init_failed.connect(self._on_init_failed)
        self.worker.check_result.connect(self._on_check_result)
        self.worker.target_known.connect(self._on_target_known)
        self.worker.announced.connect(self._on_announced)
        self.command_requested.connect(self.worker.process_command)
        self.listen_start_requested.connect(self.worker.start_listening)
        self.listen_stop_requested.connect(self.worker.stop_listening)
        self.shutdown_requested.connect(self.worker.shutdown)
        self.worker.ready.connect(self._on_ready)
        self.regenerate_to_worker.connect(self.worker.regenerate)
        self.new_conversation_requested.connect(self.worker.new_conversation)
        self.list_conversations_requested.connect(self.worker.list_conversations)
        self.switch_conversation_requested.connect(self.worker.switch_conversation)
        self.worker.stream_started.connect(self._on_stream_started)
        self.worker.stream_text.connect(self._on_stream_text)
        self.worker.conversations_listed.connect(self._on_conversations_listed)
        self.worker.conversation_loaded.connect(self._on_conversation_loaded)
        self.worker.response.connect(self._on_response)
        self.worker.failed.connect(self._on_failed)
        self.worker.user_text.connect(self._on_user_text)
        self.worker.busy_changed.connect(self._on_busy)
        self.worker.recording_changed.connect(self._on_recording)
        self.worker.speech_started.connect(self._on_speech_started)
        self.worker.speech_ended.connect(self._on_speech_ended)
        self.worker.task_result.connect(self._on_task_result)
        self.worker.stopped.connect(self.worker_thread.quit)
        self.worker_thread.finished.connect(self.worker.deleteLater)
        self.worker_thread.start()

        # Ollama health runs beside the assistant start-up, on its own thread.
        self.health_thread = QThread(self)
        self.health_worker = OllamaHealthWorker()
        self.health_worker.moveToThread(self.health_thread)
        self.health_requested.connect(self.health_worker.run)
        self.health_worker.stage_changed.connect(self._on_health_stage)
        self.health_worker.log_line.connect(self._on_health_log)
        self.health_worker.report_ready.connect(self._on_health_report)
        self.health_thread.finished.connect(self.health_worker.deleteLater)
        self.health_thread.start()
        self.health_requested.emit(*self._target)

        self.stats_thread = QThread(self)
        self.stats_worker = StatsWorker()
        self.stats_worker.moveToThread(self.stats_thread)
        self.stats_thread.started.connect(self.stats_worker.start)
        self.stats_stop_requested.connect(self.stats_worker.stop)
        self.stats_worker.stopped.connect(self.stats_thread.quit)
        self.stats_worker.updated.connect(self._on_stats)
        self.stats_thread.finished.connect(self.stats_worker.deleteLater)
        self.stats_thread.start()

    def _start_timers(self):
        # Follows the real activity state and audio level.
        self._activity_timer = QTimer(self)
        self._activity_timer.timeout.connect(self._poll_activity)
        self._activity_timer.start(40)

        # Clock, readouts and slow refreshes.
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._on_clock)
        self._clock_timer.start(1000)

        # Start-up timeouts: one to say it is slow, one to stop waiting.
        self._soft_timer = QTimer(self)
        self._soft_timer.setSingleShot(True)
        self._soft_timer.timeout.connect(self._on_soft_timeout)
        self._soft_timer.start(SOFT_TIMEOUT_MS)

        self._hard_timer = QTimer(self)
        self._hard_timer.setSingleShot(True)
        self._hard_timer.timeout.connect(self._on_hard_timeout)
        self._hard_timer.start(HARD_TIMEOUT_MS)

        self._announce_timer = QTimer(self)
        self._announce_timer.setSingleShot(True)
        self._announce_timer.timeout.connect(self._enter_home)

    # ------------------------------------------------------------------
    # Navigation, window state, companion
    # ------------------------------------------------------------------

    def _escape(self):
        """Esc stops a reply that is being written; otherwise it minimises."""
        if self._busy and self.assistant_page.streaming():
            self._stop_generation()
        else:
            self.showMinimized()

    def _go_to(self, name):
        self._select_page(str(name).upper())

    def _select_page(self, name):
        if name not in PAGE_ORDER:
            return
        self._last_page = name
        self.pages.setCurrentIndex(PAGE_ORDER.index(name))
        self.nav.set_current(name)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _update_companion(self):
        mode = self._companion_mode
        wanted = mode == "always" or (mode == "minimised" and self.isMinimized())
        if wanted and (not self.companion.isVisible() or self.companion._closing):
            self.companion.appear()
        elif not wanted and self.companion.isVisible() and not self.companion._closing:
            self.companion.disappear()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_companion()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._update_companion()

    def restore_from_companion(self):
        """Clicking the companion brings back the fullscreen window and last workspace."""
        self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self._select_page(self._last_page)
        self._update_companion()

    def _on_quality_changed(self, quality):
        if quality not in QUALITIES:
            return
        self._settings.setValue("orb_quality", quality)
        self.home_page.orb.set_quality(quality)

    def _on_companion_changed(self, mode):
        if mode not in COMPANION_MODES:
            return
        self._companion_mode = mode
        self._settings.setValue("companion_mode", mode)
        self._update_companion()

    # ------------------------------------------------------------------
    # Commands and push-to-talk
    # ------------------------------------------------------------------

    def _submit(self, text):
        text = str(text or "").strip()
        if not text or not self._usable() or self._busy:
            return
        self.assistant_page.add_user(text)
        self._busy = True
        self._sync_controls()
        self.command_requested.emit(text)

    def _begin_talk(self):
        whisper = self._startup_model.stages["whisper_model"]
        if (whisper.status != startup_model.OK or self._talk_held
                or not self._usable() or self._busy or self._recording):
            return
        self._talk_held = True
        self.listen_start_requested.emit()

    def _end_talk(self):
        if not self._talk_held:
            return
        self._talk_held = False
        self.listen_stop_requested.emit()

    def _handle_space(self, event):
        """Hold Space to talk. Returns True if the key event was used."""
        if event.key() != Qt.Key.Key_Space:
            return False
        if event.type() == QEvent.Type.KeyPress:
            if self._talk_held:
                return True
            typing = self.command_bar.input.hasFocus() and bool(self.command_bar.input.text())
            if typing or event.isAutoRepeat():
                return False
            whisper_ready = (
                self._startup_model.stages["whisper_model"].status == startup_model.OK
            )
            if self._usable() and not self._busy and whisper_ready:
                self._begin_talk()
                return True
            return False
        if self._talk_held:
            if not event.isAutoRepeat():
                self._end_talk()
            return True
        return False

    def eventFilter(self, obj, event):
        if obj is self.command_bar.input and event.type() in (
                QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            if self._handle_space(event):
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if not self._handle_space(event):
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if not self._handle_space(event):
            super().keyReleaseEvent(event)

    # ------------------------------------------------------------------
    # Worker signals
    # ------------------------------------------------------------------

    def _on_ready(self):
        self._ready = True
        self._start_failed = False
        self._evaluate_startup()
        try:
            voice = Path(self.worker.assistant.speaker.model).name
        except Exception:
            voice = "--"
        self.settings_page.set_info("VOICE MODEL", voice)
        self._refresh_fact_count()
        self._sync_controls()
        # Show the stored conversation that is already current.
        self.switch_conversation_requested.emit("")

    def _on_stream_started(self):
        self.assistant_page.begin_stream()
        self.command_bar.set_generating(True)

    def _on_stream_text(self, text):
        self.assistant_page.append_stream(text)
        current = self.assistant_page.log.current()
        if current is not None:
            self.home_page.set_response(current.text)

    def _on_response(self, text):
        self.assistant_page.finish_stream(text)
        last = self.assistant_page.log.last_assistant()
        self.home_page.set_response(last.text if last is not None and last.text else text)
        self.command_bar.set_generating(False)
        self._refresh_fact_count()

    def _stop_generation(self):
        """Stop button / Esc: cut the reply and any speech. Safe while generating."""
        if self._busy:
            self.worker.request_stop()

    def _regenerate(self, question):
        if self._busy or not self._usable():
            return
        self._busy = True
        self._sync_controls()
        self.regenerate_to_worker.emit(question)

    def _switch_conversation(self, conversation_id):
        if not self._busy:
            self.switch_conversation_requested.emit(conversation_id)

    def _new_conversation(self):
        if not self._busy:
            self.new_conversation_requested.emit()

    def _on_conversations_listed(self, conversations, current_id):
        self.assistant_page.show_history(conversations, current_id)

    def _on_conversation_loaded(self, rows, subtitle):
        self.assistant_page.load_transcript(rows, subtitle)
        self.home_page.set_response("")

    def _on_page_action(self, action, payload):
        """A generative-UI button. genui has already limited what it can be."""
        if action == "ask":
            self._submit(payload)
        elif action == "open_page":
            self._go_to(payload)

    def _on_failed(self, message):
        self._error_until = time.monotonic() + ERROR_SECONDS
        if self.assistant_page.streaming():
            self.assistant_page.finish_stream(message, failed=True)
        else:
            self.assistant_page.add_error(message)
        self.command_bar.set_generating(False)
        self.home_page.set_response(f"SYSTEM ERROR\n{message}")
        # A failed start-up leaves the controls disabled; a failed command does not.
        self._sync_controls()

    def _on_user_text(self, text):
        self.assistant_page.add_user(text, spoken=True)

    def _on_busy(self, busy):
        self._busy = bool(busy)
        self._sync_controls()

    def _on_recording(self, recording):
        self._recording = bool(recording)
        self.command_bar.set_recording(self._recording)
        if not self._recording:
            self._talk_held = False
        self._sync_controls()

    def _on_speech_started(self, levels, hop):
        self._speech_levels = levels
        self._speech_hop = float(hop) if hop else 0.03
        self._speech_t0 = time.monotonic()
        self._speaking = True

    def _on_task_result(self, kind):
        """A tool really finished: a golden pulse for success, a short amber alert otherwise."""
        if kind == "success":
            self.home_page.orb.success()
        elif kind == "attention":
            self._attention_until = time.monotonic() + ATTENTION_SECONDS

    def _on_speech_ended(self):
        self._speaking = False
        self._speech_levels = None

    def _on_stats(self, data):
        self._stats = data or {}
        self._refresh_indicators()

    def _usable(self):
        """NEXUS can take commands: built, and the start-up screen is done."""

        return self._ready and self._startup_done

    def _sync_controls(self):
        self.command_bar.set_ready(self._usable())
        self.command_bar.set_busy(self._busy)
        self.research_page.set_busy(self._busy or not self._usable())

    # ------------------------------------------------------------------
    # Live state
    # ------------------------------------------------------------------

    def _compute_state(self):
        if time.monotonic() < self._error_until or self._start_failed:
            return "error"
        if not self._startup_done:
            # While starting up the entity forms and shows what is really running
            # (see StartupScreen); its resting state follows the real verdict.
            verdict = self._startup_model.verdict()
            if verdict == startup_model.DEGRADED:
                return "warning"
            return "speaking" if self._speaking else "idle"
        if time.monotonic() < self._attention_until:
            return "warning"
        return state_from_status(
            get_status(),
            recording=self._recording,
            speaking=self._speaking,
            busy=self._busy)

    def _poll_activity(self):
        state = self._compute_state()
        if state != self._state:
            self._apply_state(state)

        level = 0.0
        if self._recording:
            level = self.worker.mic_level()
        elif self._speaking:
            level = envelope_at(
                self._speech_levels, self._speech_hop, time.monotonic() - self._speech_t0)
        self.home_page.orb.set_level(level)
        self.companion.set_level(level)
        if not self._startup_done:
            self.startup.set_audio(self._speaking, level)

    def _apply_state(self, state):
        self._state = state
        self.home_page.orb.set_state(state)
        self.companion.set_state(state)
        if self._start_failed:
            caption = "STARTUP FAILED"
        elif not self._ready and state != "error":
            caption = "STARTING UP"
        else:
            caption = describe_state(state)
        self.home_page.caption.setText(caption)
        self.system_status.setText(caption)
        self.research_page.set_activity(state == "researching")
        self._refresh_readouts()

    def _refresh_fact_count(self):
        totals = data_access.summary_counts()
        self._fact_count = totals.get("facts")

    def _refresh_readouts(self):
        home = self.home_page
        state = self._state
        home.left.set_value("CORE", describe_state(state), hot=state != "idle")
        whisper = self._startup_model.stages["whisper_model"]
        whisper_status = ("READY" if whisper.status == startup_model.OK else
                          "LOADING" if whisper.status in (startup_model.PENDING, startup_model.RUNNING)
                          else "UNAVAILABLE")
        home.left.set_value(
            "MICROPHONE",
            f"{mic_status(self._ready, self._recording, self._busy)} / WHISPER {whisper_status}",
            hot=self._recording
        )
        home.left.set_value("VOICE", "SPEAKING" if self._speaking else "STANDBY",
                            hot=self._speaking)
        home.left.set_value("RESEARCH", "ACTIVE" if state == "researching" else "IDLE",
                            hot=state == "researching")

        home.right.set_value("LANGUAGE MODEL", self._model_name())
        home.right.set_value("MEMORY ENTRIES",
                             "--" if self._fact_count is None else self._fact_count)
        fps = home.orb.measured_fps
        rendering = f"{fps:.0f} FPS  |  {home.orb.quality.upper()}" if fps else "PAUSED"
        home.right.set_value("RENDERING", rendering)
        home.right.set_value("INPUT", "PUSH-TO-TALK")
        self.settings_page.set_info("ORB RENDERING", rendering)

    def _refresh_indicators(self):
        stats = self._stats
        text = (f"CPU {system_stats.format_percent(stats.get('cpu'))}   "
                f"MEM {system_stats.format_percent(stats.get('memory'))}   "
                f"PWR {system_stats.format_battery(stats.get('battery'))}   "
                f"{datetime.now().strftime('%H:%M')}")
        self.indicators.setText(text)

    def _on_clock(self):
        self._refresh_indicators()
        self._refresh_readouts()
        if int(time.monotonic()) % 30 == 0:
            self._refresh_fact_count()

    # ------------------------------------------------------------------
    # Start-up
    # ------------------------------------------------------------------

    def _push_startup(self, *entries):
        """Show new model entries and redraw from the real state."""

        for entry in entries:
            if entry is None:
                continue
            if isinstance(entry, (list, tuple)):
                for item in entry:
                    self.startup.append_entry(item)
            else:
                self.startup.append_entry(entry)
        self.startup.apply_model(self._startup_model, self._target[1])
        self._evaluate_startup()

    def _on_startup_event(self, level, source, text, stage, state):
        entries = startup_model.apply_log(self._startup_model, level, source, text, stage, state)
        self._push_startup(entries)

    def _on_init_failed(self, message):
        self._start_failed = True
        model = self._startup_model
        model.fail_running(message, "core")
        model.fatal = "" if model.critical_failed() else message
        self._push_startup()

    def _on_check_result(self, stage, status, detail):
        model = self._startup_model
        model.begin(stage)
        self._push_startup(model.finish(stage, status, detail))
        if stage == "whisper_model" and self._ready:
            self._refresh_readouts()

    def _on_target_known(self, url, model_name, changed):
        """The live client uses another address or model: check that one too."""

        if not changed:
            return
        base = ollama_health.base_url_of(url)
        self._target = (base, model_name)
        self.worker.checked_target = self._target
        self._startup_model.reset(("ollama_server", "ollama_model", "model_ready"))
        self._startup_model.add_log(
            "INFO", "startup", f"Client uses {base} / {model_name}; checking that instead")
        self._push_startup()
        self.health_requested.emit(base, model_name)

    def _on_health_stage(self, stage, status, detail):
        model = self._startup_model
        if status == startup_model.RUNNING:
            self._push_startup(model.begin(stage))
        elif status == startup_model.SKIPPED:
            self._push_startup(model.skip(stage, detail))
        else:
            self._push_startup(model.finish(stage, status, detail))

    def _on_health_log(self, level, text):
        self._push_startup(self._startup_model.add_log(level, "ollama", text))

    def _on_health_report(self, report):
        self._startup_model.ollama_report = report
        self._push_startup()

    # --- verdict -------------------------------------------------------

    def _set_banner(self, kind, *args, **kwargs):
        if kind != self._banner_kind:
            self._banner_kind = kind
            self.startup.set_banner(*args, **kwargs)

    def _evaluate_startup(self):
        if self._startup_done:
            return

        model = self._startup_model
        verdict = model.verdict()

        if verdict == startup_model.FAILED_V:
            title, detail = model.failure_summary() or ("NEXUS COULD NOT START", "")
            self._set_banner(
                "failed:" + title + detail, title, detail,
                retry=True, cont=self._ready, quit_button=True)
            return

        if verdict == startup_model.DEGRADED:
            lines = [f"{s.label}: {s.detail or s.status}" for s in model.warnings()]
            self._set_banner(
                "degraded:" + "|".join(lines),
                "ONLINE WITH WARNINGS", "\n".join(lines),
                retry=True, cont=True, bad=False)
            return

        if verdict == startup_model.READY:
            self._set_banner("")
            if not model.announced and self._ready:
                self._announce()
            return

        # Still running: keep any timeout notice, otherwise clear.
        if self._banner_kind.startswith(("failed", "degraded")):
            self._set_banner("")

    def _announce(self):
        """Speak the start-up line once, then open Home."""

        model = self._startup_model
        if model.announced:
            return
        model.announced = True
        self._announce_requested = True
        self._push_startup(model.add_log("INFO", "startup", "All checks passed; announcing"))
        self._announce_timer.start(ANNOUNCE_FALLBACK_MS)
        self.announce_requested.emit(startup_model.ANNOUNCEMENT)

    def _on_announced(self, played):
        if self._startup_done:
            return
        self._announce_timer.stop()
        if not played:
            self._push_startup(self._startup_model.add_log(
                "WARNING", "startup", "The announcement could not be played"))
        # A short beat after the line ends, then the transition.
        QTimer.singleShot(350, self._enter_home)

    def _on_soft_timeout(self):
        model = self._startup_model
        if model.verdict() != startup_model.RUNNING_V:
            return
        names = ", ".join(model.stages[i].label for i in model.running_ids()) or "pending checks"
        self._push_startup(model.add_log("WARNING", "startup", f"Still waiting for: {names}"))
        self._set_banner(
            "slow", "STILL STARTING",
            f"This is taking longer than usual. Waiting for: {names}.",
            wait=True, quit_button=True, bad=False)

    def _on_hard_timeout(self):
        model = self._startup_model
        if model.verdict() != startup_model.RUNNING_V:
            return
        model.timed_out = True
        for stage_id in model.running_ids() + model.pending_ids():
            stage = model.stages[stage_id]
            if stage_id == "ui":
                continue
            self._push_startup(model.finish(
                stage_id, startup_model.FAILED, "no answer after 5 minutes"))

    def _keep_waiting(self):
        self._banner_kind = ""
        self.startup.set_banner("", "")
        self._soft_timer.start(SOFT_TIMEOUT_MS)

    def _retry_startup(self):
        model = self._startup_model
        stale = [s.id for s in model.stages.values()
                 if s.status in (startup_model.FAILED, startup_model.SKIPPED,
                                 startup_model.WARNING)]
        model.reset(stale)
        model.announced = False
        self._start_failed = False
        self._banner_kind = ""
        self.startup.set_banner("", "")
        self._push_startup(model.add_log("INFO", "startup", "Retrying failed checks"))

        # Rebuilds NEXUS if it never finished; otherwise only re-runs the checks.
        self.init_requested.emit()
        if any(i in stale for i in ("ollama_server", "ollama_model", "model_ready")):
            self.health_requested.emit(*self._target)

        self._soft_timer.start(SOFT_TIMEOUT_MS)
        self._hard_timer.start(HARD_TIMEOUT_MS)

    def _continue_anyway(self):
        """Open Home despite warnings or a failed optional part. Never speaks."""

        if not self._ready:
            return
        model = self._startup_model
        notes = [f"{s.label}: {s.detail or s.status}" for s in model.warnings()]
        notes += [f"{s.label}: {s.detail}" for s in model.critical_failed()]
        self._enter_home()
        if notes:
            self.home_page.set_response("STARTUP WARNINGS\n" + "\n".join(notes))

    def _enter_home(self):
        if self._startup_done:
            return
        self._startup_done = True
        self._announce_timer.stop()
        self._soft_timer.stop()
        self._hard_timer.stop()
        self._sync_controls()

        # Fade the start-up screen out, then Home in, over the dark container
        # (see apply_dark_palette). The effects are removed afterwards so the
        # orb keeps its full frame rate.
        out = QGraphicsOpacityEffect(self.startup)
        self.startup.setGraphicsEffect(out)
        fade_out = QPropertyAnimation(out, b"opacity", self)
        fade_out.setDuration(FADE_MS)
        fade_out.setStartValue(1.0)
        fade_out.setEndValue(0.0)

        def show_home():
            self.stack.setCurrentIndex(1)
            self.startup.setGraphicsEffect(None)
            effect = QGraphicsOpacityEffect(self.main_root)
            self.main_root.setGraphicsEffect(effect)
            fade_in = QPropertyAnimation(effect, b"opacity", self)
            fade_in.setDuration(FADE_MS)
            fade_in.setStartValue(0.0)
            fade_in.setEndValue(1.0)
            fade_in.finished.connect(lambda: self.main_root.setGraphicsEffect(None))
            self._fade_in = fade_in
            fade_in.start()

        fade_out.finished.connect(show_home)
        self._fade_out = fade_out
        fade_out.start()

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def closeEvent(self, event):
        self._activity_timer.stop()
        self._clock_timer.stop()
        for timer in (self._soft_timer, self._hard_timer, self._announce_timer):
            timer.stop()
        self.companion.close()

        if self.worker_thread.isRunning():
            self.command_bar.setEnabled(False)
            self.shutdown_requested.emit()
            self.worker_thread.wait(10000)
            if self.worker_thread.isRunning():
                self.worker_thread.quit()
                self.worker_thread.wait(2000)
            if self.worker_thread.isRunning():
                # Start-up is stuck inside a library call. Closing the window
                # must still work, so this is the last resort.
                self.worker_thread.terminate()
                self.worker_thread.wait(1000)

        if self.health_thread.isRunning():
            self.health_thread.quit()
            if not self.health_thread.wait(1500):
                self.health_thread.terminate()
                self.health_thread.wait(500)

        if self.stats_thread.isRunning():
            self.stats_stop_requested.emit()
            if not self.stats_thread.wait(2000):
                self.stats_thread.quit()
                self.stats_thread.wait(1000)

        event.accept()
