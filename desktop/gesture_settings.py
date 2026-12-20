"""Gesture Settings workspace for recording and managing safe hand gestures."""

from PySide6.QtCore import Qt, QTimer, QPointF
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from hand_control import config
from hand_control.gesture_library import GestureLibrary, ALLOWED_ACTIONS
from hand_control.service import HandControlService
from hand_control.trajectory import TrajectoryEncoder
from desktop.theme import make_font


class PathPreview(QWidget):
    """Small live drawing surface for the normalized index-finger path."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(190)
        self.points = []
        self.setStyleSheet("background: rgba(7, 10, 14, 180); border: 1px solid #68451f;")

    def set_points(self, points):
        self.points = list(points)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(Qt.GlobalColor.darkGray, 1, Qt.PenStyle.DotLine))
        painter.drawLine(12, self.height() // 2, self.width() - 12, self.height() // 2)
        if len(self.points) > 1:
            painter.setPen(QPen(Qt.GlobalColor.yellow, 3, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            mapped = [QPointF(12 + x * (self.width() - 24),
                             12 + y * (self.height() - 24)) for x, y in self.points]
            for first, second in zip(mapped, mapped[1:]):
                painter.drawLine(first, second)
        painter.end()


class GestureSettingsPage(QWidget):
    """Camera-backed custom gesture recorder and allowlisted profile manager."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.library = GestureLibrary(config.GESTURE_LIBRARY_PATH)
        self.encoder = TrajectoryEncoder()
        self.service = HandControlService()
        self._record_armed = False
        self._drawing = False
        self._points = []
        self._sequence = ""
        self._selected_name = None

        root = QVBoxLayout(self)
        root.setContentsMargins(40, 30, 60, 12)
        root.setSpacing(12)

        title = QLabel("GESTURE SETTINGS")
        title.setFont(make_font(22, True, 7.0))
        title.setStyleSheet("color: #FFC46E;")
        subtitle = QLabel("RECORD A MOVEMENT, PREVIEW ITS PATH, AND ASSIGN A SAFE ACTION")
        subtitle.setFont(make_font(11))
        subtitle.setStyleSheet("color: #96764C;")
        root.addWidget(title)
        root.addWidget(subtitle)

        camera_row = QHBoxLayout()
        self.camera_button = QPushButton("START CAMERA")
        self.camera_button.clicked.connect(self._toggle_camera)
        camera_row.addWidget(self.camera_button)
        self.record_button = QPushButton("ARM RECORDING")
        self.record_button.setEnabled(False)
        self.record_button.clicked.connect(self._toggle_record)
        camera_row.addWidget(self.record_button)
        self.status = QLabel("CAMERA OFF · Start the camera to begin.")
        self.status.setStyleSheet("color: #C9A879;")
        camera_row.addWidget(self.status, 1)
        root.addLayout(camera_row)

        self.preview = PathPreview()
        root.addWidget(self.preview)

        self.sequence_label = QLabel("SEQUENCE: —")
        self.sequence_label.setFont(make_font(12, True, 1.8))
        self.sequence_label.setStyleSheet("color: #FFC46E;")
        root.addWidget(self.sequence_label)

        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. Draw Down")
        form.addRow("GESTURE NAME", self.name)
        self.action = QComboBox()
        self.action.addItem("Scroll up", "scroll_up")
        self.action.addItem("Scroll down", "scroll_down")
        form.addRow("ASSIGN ACTION", self.action)
        root.addLayout(form)

        buttons = QHBoxLayout()
        self.save_button = QPushButton("SAVE GESTURE")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self._save)
        buttons.addWidget(self.save_button)
        self.update_button = QPushButton("UPDATE SELECTED")
        self.update_button.clicked.connect(self._update)
        buttons.addWidget(self.update_button)
        self.delete_button = QPushButton("DELETE SELECTED")
        self.delete_button.clicked.connect(self._delete)
        buttons.addWidget(self.delete_button)
        self.clear_button = QPushButton("CLEAR PREVIEW")
        self.clear_button.clicked.connect(self._clear_preview)
        buttons.addWidget(self.clear_button)
        root.addLayout(buttons)

        self.profiles = QListWidget()
        self.profiles.currentRowChanged.connect(self._select_profile)
        self.profiles.setMinimumHeight(120)
        root.addWidget(self.profiles, 1)
        note = QLabel(
            "Workflow: start camera → activate with your existing right-hand PEACE hold → "
            "arm recording → draw with right-hand POINT → return to another pose → save. "
            "Only Scroll up and Scroll down actions are available."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #96764C;")
        root.addWidget(note)

        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._poll)
        self._refresh_profiles()

    def _toggle_camera(self):
        if self.service.is_running:
            self._stop_camera()
            return
        try:
            self.service.start()
        except Exception as error:
            self.status.setText(f"CAMERA ERROR · {error}")
            return
        self.camera_button.setText("STOP CAMERA")
        self.record_button.setEnabled(True)
        self.status.setText("CAMERA STARTING · Activate with right-hand PEACE.")
        self.timer.start()

    def _stop_camera(self):
        self.timer.stop()
        self._record_armed = False
        self._drawing = False
        try:
            self.service.stop(timeout=5.0)
        except Exception:
            pass
        self.camera_button.setText("START CAMERA")
        self.record_button.setText("ARM RECORDING")
        self.record_button.setEnabled(False)
        self.status.setText("CAMERA OFF")
        self._clear_preview()

    def _toggle_record(self):
        self._record_armed = not self._record_armed
        self._drawing = False
        self._points = []
        self._sequence = ""
        self.preview.set_points([])
        self.record_button.setText("CANCEL RECORDING" if self._record_armed else "ARM RECORDING")
        self.save_button.setEnabled(False)
        self.sequence_label.setText("SEQUENCE: waiting for right-hand POINT")
        self.status.setText("ARMED · Hold POINT and draw a clear path." if self._record_armed
                            else "Recording cancelled.")

    def _poll(self):
        snapshot = self.service.snapshot
        if snapshot.error:
            self.status.setText(f"HAND TRACKING ERROR · {snapshot.error}")
            return
        if not snapshot.running:
            self.status.setText("CAMERA STARTING...")
            return
        if not snapshot.activation.active:
            self.status.setText(snapshot.activation.prompt)
            return
        right = next((item for item in snapshot.detections
                      if item.handedness == "Right"), None)
        is_point = bool(right and right.gesture.value == "point")
        if self._record_armed and is_point and snapshot.pointer_position:
            self._drawing = True
            self._points.append(snapshot.pointer_position)
            self.preview.set_points(self._points)
            self._sequence = self.encoder.encode(self._points)
            self.sequence_label.setText(f"SEQUENCE: {self._sequence or 'keep drawing...'}")
            self.status.setText(f"RECORDING PATH · {len(self._points)} samples · {snapshot.fps:.0f} FPS")
        elif self._record_armed and self._drawing:
            self._drawing = False
            self._record_armed = False
            self.record_button.setText("ARM RECORDING")
            self._sequence = self.encoder.encode(self._points)
            valid = bool(self._sequence)
            self.save_button.setEnabled(valid)
            self.sequence_label.setText(f"SEQUENCE: {self._sequence or 'path too short — try again'}")
            self.status.setText("PATH CAPTURED · Name it and save." if valid
                                else "PATH TOO SHORT · Record a larger movement.")
        else:
            gesture = right.gesture.value.upper().replace("_", " ") if right else "NO RIGHT HAND"
            self.status.setText(f"ACTIVE · {gesture} · {snapshot.hands_detected} hand(s)")

    def _save(self):
        try:
            profile = self.library.add(
                self.name.text(), self._sequence, self.action.currentData()
            )
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Could not save gesture", str(error))
            return
        self.name.clear()
        self._clear_preview()
        self._refresh_profiles()
        self.status.setText(f"SAVED · {profile['name']}")

    def _update(self):
        if not self._selected_name:
            return
        try:
            self.library.update(
                self._selected_name,
                new_name=self.name.text().strip() or None,
                action_id=self.action.currentData(),
            )
        except (ValueError, KeyError, OSError) as error:
            QMessageBox.warning(self, "Could not update gesture", str(error))
            return
        self._refresh_profiles()
        self.status.setText("GESTURE UPDATED")

    def _delete(self):
        if not self._selected_name:
            return
        answer = QMessageBox.question(self, "Delete gesture",
                                      f"Delete '{self._selected_name}'?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.library.delete(self._selected_name)
        self._selected_name = None
        self._refresh_profiles()
        self.status.setText("GESTURE DELETED")

    def _select_profile(self, row):
        profiles = self.library.list_profiles()
        if row < 0 or row >= len(profiles):
            self._selected_name = None
            return
        profile = profiles[row]
        self._selected_name = profile["name"]
        self.name.setText(profile["name"])
        index = self.action.findData(profile["action_id"])
        if index >= 0:
            self.action.setCurrentIndex(index)
        self.sequence_label.setText(f"SEQUENCE: {profile['sequence']}")

    def _refresh_profiles(self):
        selected = self._selected_name
        self.profiles.clear()
        for item in self.library.list_profiles():
            self.profiles.addItem(
                f"{item['name']}   ·   {item['sequence']}   →   {item['action_id'].replace('_', ' ')}"
            )
        if selected:
            for row in range(self.profiles.count()):
                if self.profiles.item(row).text().startswith(selected + "   "):
                    self.profiles.setCurrentRow(row)
                    break

    def _clear_preview(self):
        self._points = []
        self._sequence = ""
        self._drawing = False
        self.preview.set_points([])
        self.sequence_label.setText("SEQUENCE: —")
        self.save_button.setEnabled(False)

    def shutdown(self):
        self.timer.stop()
        if self.service.is_running:
            self._stop_camera()


    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)


def main():
    """Run this workspace alone for camera and gesture-library testing."""
    import sys
    from PySide6.QtWidgets import QApplication
    from desktop.theme import STYLE_SHEET, apply_dark_palette

    app = QApplication(sys.argv)
    app.setApplicationName("NEXUS Gesture Settings")
    app.setStyle("Fusion")
    apply_dark_palette(app)
    page = GestureSettingsPage()
    page.setWindowTitle("NEXUS - Gesture Settings")
    page.setMinimumSize(850, 720)
    page.setStyleSheet(STYLE_SHEET)
    page.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
