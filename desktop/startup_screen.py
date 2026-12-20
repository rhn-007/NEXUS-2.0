"""The NEXUS start-up screen.

Shown before Home. It draws only what the StartupModel reports: real log lines,
real health statuses, and progress that moves only when an operation really
finishes. The orb powers up from that same progress.
"""

import html

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import math

from desktop.hud_widgets import HudBackground
from desktop.entity import EntityView, get_controller as entity_controller
from desktop.startup_model import (
    DEGRADED,
    FAILED,
    FAILED_V,
    H_INITIALIZING,
    H_OFFLINE,
    H_ONLINE,
    H_UNAVAILABLE,
    H_WARNING,
    OK,
    READY,
    RUNNING,
    WARNING,
    health_rows,
)
from desktop.theme import AMBER, GOLD, HOT, make_font, mono_font, rgba

STATUS_COLOURS = {
    H_ONLINE: "#FFE2A8",
    H_INITIALIZING: "#FFA33A",
    H_WARNING: "#FF9A3C",
    H_OFFLINE: "#FF6A4A",
    H_UNAVAILABLE: "#FF6A4A",
}

LOG_COLOURS = {
    "ok": "#FFC468",
    "running": "#8F7650",
    "warning": "#FF9A3C",
    "failed": "#FF6A4A",
}

LOG_TAGS = {
    "ok": "[ OK ]",
    "running": "[ .. ]",
    "warning": "[WARN]",
    "failed": "[FAIL]",
}


# What each real start-up operation emphasises while it is running.
HINT_NAMES = ("inward", "crackle", "core", "ringspin", "pulse")
STAGE_HINTS = {
    "ui": dict(core=0.5),
    "memory": dict(core=0.7), "language": dict(core=0.7), "knowledge": dict(core=0.7),
    "conversation": dict(core=0.7), "observer": dict(core=0.7), "llm": dict(core=0.7),
    "tools": dict(core=0.7), "intent": dict(core=0.7),
    "ollama_server": dict(ringspin=1.0),            # connecting to Ollama: orbits become active
    "ollama_model": dict(ringspin=0.8),
    "model_ready": dict(inward=1.0),                # loading the model: particles converge on the core
    "whisper_model": dict(crackle=1.0),             # loading Whisper: filaments become active
    "voice_input": dict(pulse=1.0), "microphone": dict(pulse=1.0),
    "speech": dict(core=1.0), "speech_files": dict(core=1.0),   # TTS: core illumination rises
}


class HudPanel(QWidget):
    """A dark panel with an orange border and a small title."""

    def __init__(self, title, parent=None):
        super().__init__(parent)
        self._title = title
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(20, 46, 20, 18)
        self.body.setSpacing(8)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(rgba(AMBER, 70), 1))
        painter.setBrush(QBrush(QColor(8, 10, 14, 220)))
        painter.drawRoundedRect(rect, 16, 16)

        painter.setPen(QPen(rgba(AMBER, 140), 2))
        painter.drawLine(QPointF(20, 38), QPointF(54, 38))

        painter.setFont(make_font(11, True, 3.2))
        painter.setPen(rgba(GOLD))
        painter.drawText(QRectF(20, 12, rect.width() - 40, 22),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         self._title)
        painter.end()


class HealthPanel(HudPanel):
    """Rows of label, status and detail, rebuilt from health_rows()."""

    def __init__(self, parent=None):
        super().__init__("SYSTEM HEALTH", parent)
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(12)
        self._grid.setVerticalSpacing(11)
        self._grid.setColumnStretch(0, 1)
        self.body.addLayout(self._grid)
        self.body.addStretch(1)
        self._rows = {}

    def set_rows(self, rows):
        for index, (label, status, detail) in enumerate(rows):
            widgets = self._rows.get(label)
            if widgets is None:
                name = QLabel(label)
                name.setFont(make_font(11, False, 2.2))
                name.setStyleSheet("color: rgb(168, 132, 86);")
                state = QLabel("")
                state.setFont(make_font(11, True, 2.0))
                state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                note = QLabel("")
                note.setFont(make_font(11))
                note.setWordWrap(True)
                note.setStyleSheet("color: rgb(150, 122, 86);")
                self._grid.addWidget(name, index * 2, 0)
                self._grid.addWidget(state, index * 2, 1)
                self._grid.addWidget(note, index * 2 + 1, 0, 1, 2)
                widgets = (name, state, note)
                self._rows[label] = widgets
            _name, state, note = widgets
            state.setText(status)
            state.setStyleSheet(f"color: {STATUS_COLOURS.get(status, '#FFA33A')};")
            note.setText(str(detail or ""))
            note.setVisible(bool(detail))


class StartupScreen(HudBackground):
    retry_requested = Signal()
    continue_requested = Signal()
    keep_waiting_requested = Signal()
    quit_requested = Signal()

    MARGIN = 64
    GAP = 18

    def __init__(self, quality="balanced", parent=None):
        super().__init__(parent)
        self._progress = 0.0
        self._verdict = "running"
        self._banner_visible = False
        self._orb_centre = QPointF(0, 0)
        self._orb_side = 0
        self._lines = 0
        self._speaking = False

        self.brand = QLabel("N E X U S", self)
        self.brand.setFont(make_font(18, True, 6.0))
        self.brand.setStyleSheet("color: rgb(255, 170, 70);")
        self.subtitle = QLabel("INITIALIZATION", self)
        self.subtitle.setFont(make_font(11, False, 4.0))
        self.subtitle.setStyleSheet("color: rgb(150, 118, 76);")
        self.status = QLabel("SYSTEM STATUS: INITIALIZING", self)
        self.status.setFont(make_font(12, True, 3.4))
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status.setStyleSheet("color: rgb(255, 190, 100);")

        # Live log.
        self.log_panel = HudPanel("NEXUS INITIALIZATION", self)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(600)
        self.log.setFont(mono_font(12))
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none; color: #CDBB9C; }")
        self.log_panel.body.addWidget(self.log, 1)

        # Health.
        self.health = HealthPanel(self)

        # Orb and progress read-out.
        self.orb = EntityView(self, quality=quality, label="entity[startup]")
        self.orb.set_boot(0.0, True)
        self._last_verdict = None

        self.percent = QLabel("0%", self)
        self.percent.setFont(make_font(30, True, 4.0))
        self.percent.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.percent.setStyleSheet("color: rgb(255, 214, 140);")
        self.counts = QLabel("", self)
        self.counts.setFont(make_font(11, False, 3.0))
        self.counts.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.counts.setStyleSheet("color: rgb(170, 134, 88);")
        self.current = QLabel("", self)
        self.current.setFont(make_font(12, False, 2.6))
        self.current.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.current.setStyleSheet("color: rgb(255, 176, 80);")

        # Failure / warning banner.
        self.banner = QWidget(self)
        banner_layout = QVBoxLayout(self.banner)
        banner_layout.setContentsMargins(0, 0, 0, 0)
        banner_layout.setSpacing(6)
        self.banner_title = QLabel("")
        self.banner_title.setFont(make_font(13, True, 3.0))
        self.banner_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner_title.setWordWrap(True)
        self.banner_detail = QLabel("")
        self.banner_detail.setFont(make_font(12))
        self.banner_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner_detail.setWordWrap(True)
        self.banner_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.banner_detail.setStyleSheet("color: rgb(226, 200, 160);")
        banner_layout.addWidget(self.banner_title)
        banner_layout.addWidget(self.banner_detail)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        self.retry_button = self._button("RETRY", self.retry_requested.emit)
        self.wait_button = self._button("KEEP WAITING", self.keep_waiting_requested.emit)
        self.continue_button = self._button("CONTINUE ANYWAY", self.continue_requested.emit)
        self.copy_button = self._button("COPY LOG", self._copy_log)
        self.quit_button = self._button("EXIT NEXUS", self.quit_requested.emit)
        for button in (self.retry_button, self.wait_button, self.continue_button,
                       self.copy_button, self.quit_button):
            row.addWidget(button)
        row.addStretch(1)
        banner_layout.addLayout(row)
        self.banner.hide()

        self._log_text = ""

    def _button(self, text, handler):
        button = QPushButton(text)
        button.setFont(make_font(11, True, 2.0))
        button.setFixedHeight(36)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(handler)
        return button

    # ------------------------------------------------------------------
    # Updates from the model
    # ------------------------------------------------------------------

    def append_entry(self, entry):
        """Add one real log line."""

        stamp = f'<span style="color:#7d6a4a">{html.escape(entry.stamp)}</span>'
        text = html.escape(entry.text)

        if entry.kind in LOG_TAGS:
            colour = LOG_COLOURS[entry.kind]
            line = (f'{stamp} <span style="color:{colour}; font-weight:bold">'
                    f'{LOG_TAGS[entry.kind]}</span> '
                    f'<span style="color:#E8D6B4">{text}</span>')
        else:
            source = entry.source.split(".")[-1]
            colour = "#FF9A3C" if entry.level in ("WARNING", "ERROR", "CRITICAL") else "#8F7B5A"
            line = (f'{stamp} <span style="color:{colour}">  {html.escape(source)}: {text}</span>')

        self.log.appendHtml(line)
        self._log_text += f"{entry.stamp}  {entry.level:<7}  {entry.source}: {entry.text}\n"

    def apply_model(self, model, model_name=""):
        """Redraw everything that depends on real state."""

        done, total = model.counts()
        fraction = model.progress()
        self._progress = fraction
        verdict = model.verdict()
        self._verdict = verdict

        self.percent.setText(f"{int(fraction * 100)}%")
        self.counts.setText(f"{done} OF {total} CHECKS COMPLETE")
        self.current.setText((model.current_label() + " ...").upper() if model.current_label() else "")

        self.health.set_rows(health_rows(model, model_name))

        self.orb.set_boot(self._boot_for(fraction, verdict))
        self._drive_entity(model, verdict)

        label = {
            "running": "INITIALIZING",
            READY: "ALL SYSTEMS ONLINE",
            DEGRADED: "ONLINE WITH WARNINGS",
            FAILED_V: "STARTUP FAILED",
        }.get(verdict, "INITIALIZING")
        self.status.setText(f"SYSTEM STATUS: {label}")
        colour = "#FF6A4A" if verdict == FAILED_V else "#FFBE64"
        self.status.setStyleSheet(f"color: {colour};")

        if verdict == READY:
            self.current.setText("ALL CHECKS PASSED")

        self.update()

    @staticmethod
    def _boot_for(fraction, verdict):
        """The entity is complete as soon as start-up is, even if optional parts are still loading."""

        if verdict in (READY, DEGRADED):
            return 1.0
        if verdict == FAILED_V:
            # Still operational, just reporting a problem: show the formed entity, not a stalled spark.
            return max(0.6, min(0.97, fraction))
        return max(0.06, min(0.97, fraction))

    def _drive_entity(self, model, verdict):
        """Emphasise what the entity shows from the real operations running right now."""

        hints = {}
        if verdict not in (READY, DEGRADED, FAILED_V):
            for stage_id in model.running_ids():
                for name, value in STAGE_HINTS.get(stage_id, {}).items():
                    hints[name] = max(hints.get(name, 0.0), value)
        entity_controller().set_hint(**{name: hints.get(name, 0.0) for name in HINT_NAMES})

        if verdict != self._last_verdict:
            if verdict in (READY, DEGRADED) and self._last_verdict not in (READY, DEGRADED):
                self.orb.success()          # the system checks really are complete
            self._last_verdict = verdict

    def set_audio(self, speaking, level):
        """Tracks whether the start-up line is being spoken (the window drives the entity)."""

        self._speaking = bool(speaking)

    def set_banner(self, title, detail, retry=False, wait=False, cont=False,
                   quit_button=False, copy=True, bad=True):
        """Show (or hide, when title is empty) the message area."""

        visible = bool(title)
        self.banner_title.setText(title)
        self.banner_title.setStyleSheet(
            f"color: {'#FF7A52' if bad else '#FFB04C'};")
        self.banner_detail.setText(detail or "")
        self.retry_button.setVisible(retry)
        self.wait_button.setVisible(wait)
        self.continue_button.setVisible(cont)
        self.quit_button.setVisible(quit_button)
        self.copy_button.setVisible(copy and visible)
        if visible != self._banner_visible:
            self._banner_visible = visible
            self.banner.setVisible(visible)
            self._layout()
        self.update()

    def log_text(self):
        return self._log_text

    def _copy_log(self):
        QGuiApplication.clipboard().setText(self._log_text)

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout()

    def _layout(self):
        width, height = self.width(), self.height()
        if width < 200 or height < 200:
            return

        margin, gap = self.MARGIN, self.GAP
        top = 100
        bottom = 40

        self.brand.setGeometry(margin, 40, 320, 30)
        self.subtitle.setGeometry(margin, 68, 320, 20)
        self.status.setGeometry(width - margin - 520, 40, 520, 30)

        panel_w = int(max(250, min(470, (width - 2 * margin - 2 * gap - 400) / 2)))
        panel_h = height - top - bottom
        self.log_panel.setGeometry(margin, top, panel_w, panel_h)
        self.health.setGeometry(width - margin - panel_w, top, panel_w, panel_h)

        col_x = margin + panel_w + gap
        col_w = width - margin - panel_w - gap - col_x

        banner_h = 0
        if self._banner_visible:
            banner_h = 150
            self.banner.setGeometry(col_x, height - bottom - banner_h, col_w, banner_h)

        text_h = 96
        avail_h = height - top - bottom - banner_h - text_h
        side = int(max(180, min(col_w, avail_h)))
        cx = col_x + col_w / 2.0
        cy = top + avail_h / 2.0 + 6
        self.orb.setGeometry(int(cx - side / 2), int(cy - side / 2), side, side)
        self._orb_centre = QPointF(cx, cy)
        self._orb_side = side

        text_top = int(cy + side * 0.5 + 4)
        self.percent.setGeometry(int(cx - col_w / 2), text_top, int(col_w), 44)
        self.counts.setGeometry(int(cx - col_w / 2), text_top + 42, int(col_w), 20)
        self.current.setGeometry(int(cx - col_w / 2), text_top + 64, int(col_w), 22)

    # ------------------------------------------------------------------
    # Progress ring
    # ------------------------------------------------------------------

    def paintEvent(self, event):
        super().paintEvent(event)

        if self._orb_side <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx, cy = self._orb_centre.x(), self._orb_centre.y()
        side = float(self._orb_side)
        radius = side * 0.49

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(rgba(AMBER, 40), 1))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        painter.setPen(QPen(rgba(AMBER, 62), 1))
        for index in range(120):
            angle = math.radians(index * 3)
            inner = radius * 1.012
            outer = radius * (1.045 if index % 5 == 0 else 1.027)
            painter.drawLine(
                QPointF(cx + math.cos(angle) * inner, cy + math.sin(angle) * inner),
                QPointF(cx + math.cos(angle) * outer, cy + math.sin(angle) * outer))

        if self._progress > 0:
            colour = rgba((255, 106, 74) if self._verdict == FAILED_V else HOT)
            rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
            span = int(-self._progress * 360 * 16)
            painter.setPen(QPen(rgba(AMBER, 70), 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, 90 * 16, span)
            painter.setPen(QPen(colour, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, 90 * 16, span)

        painter.end()
