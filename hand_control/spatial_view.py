"""Fullscreen PySide6 renderer for the standalone spatial workspace."""

from __future__ import annotations


def run_spatial_workspace(controller) -> int:
    """Display virtual panels and tracked hands; no desktop input is emitted."""
    from PySide6.QtCore import Qt, QTimer, QRectF
    from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush
    from PySide6.QtWidgets import QApplication, QWidget

    class Workspace(QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("NEXUS Spatial Workspace")
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setStyleSheet("background-color: #08090c;")
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.update)
            self.timer.start(33)

        def keyPressEvent(self, event):
            if event.key() in (Qt.Key.Key_Q, Qt.Key.Key_Escape):
                self.close()
            else:
                super().keyPressEvent(event)

        def paintEvent(self, event):
            state = controller.last_state
            width, height = self.width(), self.height()
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QColor(7, 9, 13))

            # Subtle spatial grid.
            grid_pen = QPen(QColor(255, 130, 30, 22), 1)
            painter.setPen(grid_pen)
            step = 48
            for x in range(0, width, step):
                painter.drawLine(x, 0, x, height)
            for y in range(0, height, step):
                painter.drawLine(0, y, width, y)

            painter.setPen(QColor(255, 174, 82))
            painter.setFont(QFont("Segoe UI", 15, QFont.Weight.DemiBold))
            painter.drawText(36, 48, "N E X U S   /   SPATIAL WORKSPACE")
            painter.setPen(QColor(155, 164, 177))
            painter.setFont(QFont("Segoe UI", 10))
            instruction = (
                "PINCH TO MOVE  •  PINCH CORNER TO RESIZE  •  TWO FINGERS + WRIST TURN TO ROTATE"
                if state.get("active")
                else "HOLD RIGHT-HAND PEACE FOR 2 SECONDS TO ACTIVATE"
            )
            painter.drawText(38, 72, instruction)

            panels = state.get("panels", ())
            held = state.get("held_by", {})
            for panel in panels:
                cx = panel["x"] * width
                cy = panel["y"] * height
                pw = panel["width"] * width
                ph = panel["height"] * height
                painter.save()
                painter.translate(cx, cy)
                painter.rotate(panel.get("rotation", 0.0) * 57.295779513)
                rect = QRectF(-pw / 2, -ph / 2, pw, ph)
                is_held = panel["id"] in held.values()
                accent = QColor(255, 155, 55) if is_held else QColor(255, 125, 35)
                for glow_width, alpha in ((13, 18), (7, 35)):
                    glow = QColor(accent)
                    glow.setAlpha(alpha)
                    painter.setPen(QPen(glow, glow_width))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRoundedRect(rect, 13, 13)
                fill = QColor(20, 22, 28, 224)
                painter.setPen(QPen(accent, 2 if is_held else 1.4))
                painter.setBrush(QBrush(fill))
                painter.drawRoundedRect(rect, 13, 13)

                # The lower-right grip is the dedicated resize target.
                handle_x, handle_y = rect.right(), rect.bottom()
                painter.setPen(QPen(accent, 1.5))
                painter.setBrush(QBrush(QColor(255, 155, 55, 70)))
                painter.drawEllipse(QRectF(handle_x - 7, handle_y - 7, 14, 14))
                painter.drawLine(int(handle_x - 3), int(handle_y + 3),
                                 int(handle_x + 3), int(handle_y - 3))

                painter.setPen(QColor(255, 190, 120))
                painter.setFont(QFont("Segoe UI", 12, QFont.Weight.DemiBold))
                painter.drawText(rect.adjusted(16, 12, -12, -12),
                                 Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft,
                                 panel["id"].replace("-", " ").upper())
                painter.setPen(QColor(130, 143, 160))
                painter.setFont(QFont("Segoe UI", 9))
                painter.drawText(rect.adjusted(16, 38, -12, -10),
                                 Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft,
                                 "PINCH CENTER: MOVE  /  CORNER: RESIZE  /  TWO FINGERS: ROTATE")
                painter.restore()

            side_colors = {
                "Left": QColor(90, 190, 255),
                "Right": QColor(255, 170, 70),
            }
            for side, position in state.get("hands", {}).items():
                x, y, _ = position
                px, py = x * width, y * height
                color = side_colors.get(side, QColor(255, 255, 255))
                painter.setPen(QPen(color, 2))
                painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), 35)))
                painter.drawEllipse(QRectF(px - 19, py - 19, 38, 38))
                painter.setBrush(QBrush(color))
                painter.drawEllipse(QRectF(px - 4, py - 4, 8, 8))
                painter.setPen(color)
                painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
                painter.drawText(int(px + 24), int(py - 10), side.upper())

            painter.setPen(QColor(130, 140, 155))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(36, height - 28,
                             "SPATIAL TRACKING  •  WINDOWS INPUT DISABLED  •  Q / ESC TO EXIT")
            painter.end()

    app = QApplication.instance() or QApplication([])
    window = Workspace()
    window.showFullScreen()
    window.activateWindow()
    window.setFocus()
    return app.exec()
