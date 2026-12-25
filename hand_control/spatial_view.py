"""PySide6 presentation: the panel overlay and the control/settings window.

Both widgets only read the HandIntelligence host, so another Qt front end can
embed them.
"""
from __future__ import annotations

from dataclasses import fields, replace

from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .settings import ASSIGNABLE_GESTURES, HandSettings

ORANGE = QColor(255, 140, 40)
SIDE_COLORS = {"Right": QColor(255, 180, 70), "Left": QColor(255, 110, 40)}
STYLE = """
QWidget { background: #0b0b0d; color: #f2e6da; font-family: 'Segoe UI'; font-size: 10pt; }
QPushButton { border: 1px solid #ff8c28; border-radius: 6px; padding: 6px 12px; }
QPushButton:hover { background: #2a1a0c; }
QLabel#title { color: #ff8c28; font-size: 15pt; font-weight: 600; }
"""


class Overlay(QWidget):
    """Full-screen panels and hand markers.

    Transparent and click-through over Windows; opaque in spatial-only mode.
    """

    def __init__(self, host, *, transparent=True):
        super().__init__()
        self.host, self.transparent = host, transparent
        self.setWindowTitle("NEXUS Spatial Workspace")
        if transparent:
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput
                | Qt.WindowType.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Q, Qt.Key.Key_Escape):
            self.close()

    def paintEvent(self, _event):
        state = self.host.dispatcher.last_state
        width, height = self.width(), self.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.transparent:
            painter.fillRect(self.rect(), QColor(7, 8, 10))
        held = set(state["held_by"].values())
        for panel in state["panels"]:
            painter.save()
            painter.translate(panel["x"] * width, panel["y"] * height)
            painter.rotate(panel["rotation"] * 57.295779513)
            rect = QRectF(-panel["width"] * width / 2, -panel["height"] * height / 2,
                          panel["width"] * width, panel["height"] * height)
            painter.setPen(QPen(ORANGE, 3 if panel["id"] in held else 1.4))
            painter.setBrush(QColor(20, 20, 24, 225))
            painter.drawRoundedRect(rect, 13, 13)
            painter.setBrush(QColor(255, 155, 55, 110))
            painter.drawEllipse(rect.bottomRight(), 9, 9)
            painter.setPen(QColor(255, 190, 120))
            painter.drawText(rect.adjusted(16, 12, -12, -12), Qt.AlignmentFlag.AlignTop,
                             panel["id"].replace("-", " ").upper())
            painter.restore()
        for side, hand in state["hands"].items():
            x, y = hand["x"] * width, hand["y"] * height
            color = QColor(SIDE_COLORS[side])
            color.setAlpha(90 if hand["lost"] or not state["active"] else 255)
            painter.setPen(QPen(color, 4 if hand["action"] not in ("idle", "cursor") else 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(x - 16, y - 16, 32, 32))
            painter.drawText(int(x + 22), int(y - 8), f"{side.upper()}  {hand['action']}")
        snapshot = self.host.snapshot
        status = "ACTIVE" if state["active"] else "STANDBY - hold right-hand PEACE to activate"
        if snapshot is None or not snapshot.running:
            status = "HAND CONTROL OFF"
        elif snapshot.activation.hold_progress > 0:
            status += f"  {int(snapshot.activation.hold_progress * 100)}%"
        painter.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        painter.setPen(QColor(255, 174, 82))
        painter.drawText(24, height - 60, f"NEXUS HAND  •  {status}  •  CTRL+ALT+H STOPS")
        painter.end()


SETTING_LABELS = {
    "camera_index": "Camera number", "tracking_confidence": "Tracking confidence",
    "mirror_frames": "Camera already mirrored", "swap_hands": "Swap left/right hand",
    "activation_seconds": "Activation hold (s)", "windows_enabled": "Windows control",
    "nexus_enabled": "NEXUS panels", "window_swipes": "Swipe window actions",
    "confirm_sensitive_clicks": "Confirm sensitive clicks", "all_monitors": "Use all monitors",
    "cursor_sensitivity": "Cursor sensitivity", "movement_smoothing": "Movement smoothing",
    "movement_deadzone": "Movement dead zone", "rotation_smoothing": "Rotation smoothing",
    "rotation_sensitivity": "Rotation sensitivity",
    "rotation_deadzone_degrees": "Rotation dead zone (deg)",
    "scroll_sensitivity": "Scroll sensitivity", "scroll_natural": "Natural scrolling",
    "drag_threshold": "Drag threshold", "grab_confirm_frames": "Pinch confirm (frames)",
    "release_confirm_frames": "Release confirm (frames)",
    "tracking_grace_frames": "Tracking-loss grace (frames)", "hold_seconds": "Click-and-hold (s)",
    "right_click_seconds": "Right-click hold (s)", "right_click_gesture": "Right-click pose",
    "scroll_gesture": "Scroll pose",
}


class ControlPanel(QWidget):
    """Enable/disable, live status, calibration and settings."""

    def __init__(self, host, overlay=None):
        super().__init__()
        self.host, self.overlay = host, overlay
        self._corner = None
        self.setWindowTitle("NEXUS Hand Control")
        self.setStyleSheet(STYLE)
        root = QVBoxLayout(self)
        title = QLabel("NEXUS HAND CONTROL")
        title.setObjectName("title")
        root.addWidget(title)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        row = QHBoxLayout()
        for text, slot in (("Start", self.start), ("Stop", self.host.stop),
                           ("Calibrate", self.calibrate), ("Reset settings", self.reset)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, s=slot: s())
            row.addWidget(button)
        root.addLayout(row)
        self.hint = QLabel("Camera at eye level, both hands visible, light in front of you.")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        form_host = QWidget()
        form = QFormLayout(form_host)
        self.editors = {}
        for item in fields(HandSettings):
            editor = self._editor(item.name, getattr(host.settings, item.name))
            if editor is not None:
                self.editors[item.name] = editor
                form.addRow(SETTING_LABELS[item.name], editor)
        apply = QPushButton("Apply and save settings")
        apply.clicked.connect(lambda _=False: self.apply())
        form.addRow(apply)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(form_host)
        root.addWidget(scroll)
        self.resize(460, 640)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)
        self._ticks = 0

    def _editor(self, name, value):
        if name in ("left", "right", "top", "bottom"):
            return None  # set by calibration
        if isinstance(value, bool):
            box = QCheckBox()
            box.setChecked(value)
            return box
        if isinstance(value, str):
            box = QComboBox()
            box.addItems(ASSIGNABLE_GESTURES)
            box.setCurrentText(value)
            return box
        box = QSpinBox() if isinstance(value, int) else QDoubleSpinBox()
        if isinstance(box, QDoubleSpinBox):
            box.setDecimals(3)
            box.setSingleStep(0.005 if name in ("movement_deadzone", "drag_threshold") else 0.05)
        box.setRange(*HandSettings.LIMITS[name])
        box.setValue(value)
        return box

    def _values(self):
        result = {}
        for name, editor in self.editors.items():
            if isinstance(editor, QCheckBox):
                result[name] = editor.isChecked()
            elif isinstance(editor, QComboBox):
                result[name] = editor.currentText()
            else:
                result[name] = editor.value()
        return result

    def apply(self):
        self.host.update_settings(replace(self.host.settings, **self._values()))

    def reset(self):
        defaults = HandSettings()
        self.host.update_settings(defaults)
        for name, editor in self.editors.items():
            value = getattr(defaults, name)
            if isinstance(editor, QCheckBox):
                editor.setChecked(value)
            elif isinstance(editor, QComboBox):
                editor.setCurrentText(value)
            else:
                editor.setValue(value)

    def start(self):
        try:
            self.host.start()
        except Exception as error:
            self.hint.setText(f"Could not start: {type(error).__name__}: {error}")

    def calibrate(self):
        """Three clicks: begin, capture top-left, capture bottom-right."""
        snapshot = self.host.snapshot
        hands = {side: (x, y) for side, x, y, _ in (snapshot.hand_positions if snapshot else ())}
        if self._corner is None:
            self._corner = ()
            self.host.dispatcher.cancel_all("calibrating")
            self.hint.setText("Hold your right hand at the TOP-LEFT of your comfortable reach, "
                              "then click Calibrate again (use the mouse).")
            return
        if "Right" not in hands:
            self.hint.setText("Right hand not detected. Show it and click Calibrate again.")
        elif self._corner == ():
            self._corner = hands["Right"]
            self.hint.setText("Now hold it at the BOTTOM-RIGHT and click Calibrate again.")
        else:
            (left, top), (right, bottom) = self._corner, hands["Right"]
            self._corner = None
            if right - left < 0.15 or bottom - top < 0.15:
                self.hint.setText("Those corners are too close together. Calibration unchanged.")
                return
            self.host.update_settings(replace(
                self.host.settings, left=left, right=right, top=top, bottom=bottom))
            self.hint.setText("Calibration saved.")

    def tick(self):
        if self.host.poll() == "emergency":
            self.hint.setText("Stopped with Ctrl+Alt+H.")
        if self.overlay:
            self.overlay.update()
        self._ticks += 1
        if self._ticks % 5:
            return
        snapshot, state = self.host.snapshot, self.host.dispatcher.last_state
        connected = bool(snapshot and snapshot.running and not snapshot.error)
        lines = [f"Camera: {'connected' if connected else 'off'}"
                 + (f"  ({snapshot.fps:.0f} FPS)" if connected else ""),
                 f"Activated: {'yes' if state['active'] else 'no'}"]
        detections = {d.handedness: d for d in (snapshot.detections if snapshot else ())}
        for side in ("Left", "Right"):
            hand, seen = state["hands"].get(side), detections.get(side)
            if hand is None:
                lines.append(f"{side} hand: not detected")
                continue
            text = f"{side} hand: {hand['gesture']} | {hand['action']}"
            if seen:
                text += f" | pose {seen.confidence:.0%}"
            if hand["target_type"]:
                text += f" | owns {hand['target_type']} {hand['target']}"
            if hand["lost"]:
                text += " | TRACKING LOST"
            lines.append(text)
        if state["message"]:
            lines.append(state["message"])
        if self.host.error:
            lines.append(f"Error: {self.host.error}")
        self.status.setText("\n".join(lines))

    def closeEvent(self, event):
        self.timer.stop()
        self.host.stop()
        if self.overlay:
            self.overlay.close()
        QApplication.instance().quit()
        super().closeEvent(event)
