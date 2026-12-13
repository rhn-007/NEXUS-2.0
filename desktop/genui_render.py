"""Turns validated generative-UI components (desktop/genui.py) into widgets.

It only ever receives the clean dictionaries genui produced, never model text
or code. Buttons can do nothing except emit `action_requested` for an action
that genui.is_allowed_action() accepts; the window decides what that means.
"""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from desktop import genui
from desktop.theme import make_font

TONE_COLOURS = {
    "info": QColor(255, 163, 58),
    "success": QColor(255, 214, 140),
    "warning": QColor(255, 140, 60),
    "error": QColor(255, 96, 70),
}
STATE_COLOURS = {
    "ok": QColor(255, 214, 140),
    "warn": QColor(255, 150, 60),
    "error": QColor(255, 96, 70),
    "off": QColor(120, 104, 82),
    "busy": QColor(255, 163, 58),
}
SERIES_COLOURS = [QColor(255, 163, 58), QColor(255, 224, 160), QColor(255, 120, 60),
                  QColor(200, 150, 90), QColor(255, 190, 120), QColor(170, 110, 60)]

PANEL = ("QFrame#genui { background: rgba(12, 14, 18, 200); "
         "border: 1px solid rgba(255, 160, 60, 70); border-radius: 12px; }")


def _label(text, size=13, bold=False, colour="#EADFCB", wrap=True):
    label = QLabel(str(text))
    label.setFont(make_font(size, bold))
    label.setWordWrap(wrap)
    label.setStyleSheet(f"color: {colour};")
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _panel():
    frame = QFrame()
    frame.setObjectName("genui")
    frame.setStyleSheet(PANEL)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 12, 16, 14)
    layout.setSpacing(8)
    return frame, layout


class BarsWidget(QWidget):
    """Bar and line chart drawn with QPainter (no extra dependency)."""

    def __init__(self, spec, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.setMinimumHeight(190)

    def paintEvent(self, event):
        spec = self.spec
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width, height = self.width(), self.height()
        left, right, top, bottom = 46, 12, 10, 34
        plot = QRectF(left, top, max(10, width - left - right), max(10, height - top - bottom))

        values = [v for s in spec["series"] for v in s["values"]]
        low = min(0.0, min(values))
        high = max(values)
        if high == low:
            high = low + 1.0

        painter.setFont(make_font(10))
        painter.setPen(QPen(QColor(255, 163, 58, 40), 1))
        for step in range(5):
            y = plot.bottom() - plot.height() * step / 4.0
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(QColor(150, 118, 76))
            painter.drawText(QRectF(0, y - 8, left - 6, 16),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                             f"{low + (high - low) * step / 4.0:.3g}")
            painter.setPen(QPen(QColor(255, 163, 58, 40), 1))

        labels = spec["labels"]
        count = len(labels)
        slot = plot.width() / count

        def y_of(value):
            return plot.bottom() - (value - low) / (high - low) * plot.height()

        if spec["kind"] == "bar":
            group = len(spec["series"])
            bar = max(2.0, min(34.0, slot * 0.7 / group))
            for s_index, series in enumerate(spec["series"]):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(SERIES_COLOURS[s_index % len(SERIES_COLOURS)])
                for index, value in enumerate(series["values"]):
                    x = plot.left() + slot * index + (slot - bar * group) / 2.0 + bar * s_index
                    top_y = y_of(max(value, 0.0))
                    base = y_of(max(low, 0.0))
                    painter.drawRoundedRect(QRectF(x, top_y, bar - 1, max(1.0, base - top_y)), 2, 2)
        else:
            for s_index, series in enumerate(spec["series"]):
                colour = SERIES_COLOURS[s_index % len(SERIES_COLOURS)]
                painter.setPen(QPen(colour, 2))
                points = [QPointF(plot.left() + slot * (i + 0.5), y_of(v))
                          for i, v in enumerate(series["values"])]
                for a, b in zip(points, points[1:]):
                    painter.drawLine(a, b)
                painter.setBrush(colour)
                for point in points:
                    painter.drawEllipse(point, 3, 3)

        painter.setPen(QColor(170, 134, 88))
        every = max(1, count // 10)
        for index in range(0, count, every):
            painter.drawText(QRectF(plot.left() + slot * index - 10, plot.bottom() + 6, slot + 20, 20),
                             int(Qt.AlignmentFlag.AlignHCenter), labels[index])
        painter.end()


class MeterWidget(QWidget):
    def __init__(self, value, tone, parent=None):
        super().__init__(parent)
        self.value = value
        self.tone = TONE_COLOURS[tone]
        self.setFixedHeight(10)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0, 1, self.width(), 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 163, 58, 30))
        painter.drawRoundedRect(rect, 4, 4)
        painter.setBrush(self.tone)
        painter.drawRoundedRect(QRectF(0, 1, rect.width() * self.value / 100.0, 8), 4, 4)
        painter.end()


class Dot(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.colour = STATE_COLOURS.get(state, STATE_COLOURS["off"])
        self.setFixedSize(14, 14)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.colour)
        painter.drawEllipse(QPointF(7, 7), 5, 5)
        painter.end()


class ComponentView(QWidget):
    """Shows a list of validated components, one under another."""

    action_requested = Signal(str, str)

    def __init__(self, components, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(10)
        for spec in components:
            builder = BUILDERS.get(spec.get("type"))
            if builder is None:
                continue
            try:
                layout.addWidget(builder(self, spec))
            except Exception as error:      # one bad component must not break the reply
                layout.addWidget(_label(f"(component could not be drawn: {error.__class__.__name__})",
                                        11, colour="#FF7A50"))

    def _emit(self, action, payload):
        if genui.is_allowed_action(action, payload):
            self.action_requested.emit(action, payload)


# -- builders ---------------------------------------------------------

def _card(view, spec):
    frame, layout = _panel()
    accent = TONE_COLOURS[spec["tone"]]
    layout.addWidget(_label(spec["title"], 15, True, accent.name()))
    if spec["subtitle"]:
        layout.addWidget(_label(spec["subtitle"], 11, colour="#96764C"))
    if spec["body"]:
        layout.addWidget(_label(spec["body"], 13))
    for fact in spec["facts"]:
        row = QHBoxLayout()
        row.addWidget(_label(fact["label"], 12, colour="#A88456", wrap=False))
        row.addStretch(1)
        row.addWidget(_label(fact["value"], 12, True, wrap=False))
        layout.addLayout(row)
    return frame


def _table(view, spec):
    frame, layout = _panel()
    if spec["title"]:
        layout.addWidget(_label(spec["title"], 14, True, "#FFC468"))
    table = QTableWidget(len(spec["rows"]), len(spec["columns"]))
    table.setHorizontalHeaderLabels(spec["columns"])
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    table.setStyleSheet(
        "QTableWidget { background: transparent; border: none; gridline-color: rgba(255,160,60,35); }"
        "QHeaderView::section { background: rgba(255,150,50,22); color: #FFC468; border: none;"
        " padding: 6px; font-weight: bold; }")
    for r, row in enumerate(spec["rows"]):
        for c, cell in enumerate(row):
            item = QTableWidgetItem(cell)
            table.setItem(r, c, item)
    table.setSortingEnabled(bool(spec["sortable"]))
    table.setMinimumHeight(min(360, 34 + 30 * (len(spec["rows"]) + 1)))
    layout.addWidget(table)
    return frame


def _chart(view, spec):
    frame, layout = _panel()
    if spec["title"]:
        title = spec["title"] + (f"  ({spec['unit']})" if spec["unit"] else "")
        layout.addWidget(_label(title, 14, True, "#FFC468"))
    layout.addWidget(BarsWidget(spec))
    if len(spec["series"]) > 1 or spec["series"][0]["name"]:
        legend = QHBoxLayout()
        for index, series in enumerate(spec["series"]):
            colour = SERIES_COLOURS[index % len(SERIES_COLOURS)].name()
            legend.addWidget(_label(f"■ {series['name'] or 'series ' + str(index + 1)}", 11,
                                    colour=colour, wrap=False))
        legend.addStretch(1)
        layout.addLayout(legend)
    return frame


def _progress(view, spec):
    frame, layout = _panel()
    row = QHBoxLayout()
    row.addWidget(_label(spec["label"], 13, True, wrap=False))
    row.addStretch(1)
    row.addWidget(_label(f"{spec['value']:.0f}%", 13, True, TONE_COLOURS[spec["tone"]].name(), wrap=False))
    layout.addLayout(row)
    layout.addWidget(MeterWidget(spec["value"], spec["tone"]))
    if spec["detail"]:
        layout.addWidget(_label(spec["detail"], 11, colour="#96764C"))
    return frame


def _status(view, spec):
    frame, layout = _panel()
    if spec["title"]:
        layout.addWidget(_label(spec["title"], 14, True, "#FFC468"))
    for item in spec["items"]:
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(Dot(item["state"]))
        row.addWidget(_label(item["label"], 13, wrap=False))
        row.addStretch(1)
        if item["detail"]:
            row.addWidget(_label(item["detail"], 12, colour="#A88456", wrap=False))
        layout.addLayout(row)
    return frame


def _list(view, spec):
    frame, layout = _panel()
    if spec["title"]:
        layout.addWidget(_label(spec["title"], 14, True, "#FFC468"))
    for index, text in enumerate(spec["items"], start=1):
        marker = f"{index}." if spec["ordered"] else "•"
        layout.addWidget(_label(f"{marker}  {text}", 13))
    return frame


def _expandable(view, spec):
    frame, layout = _panel()
    toggle = QPushButton()
    toggle.setFont(make_font(13, True))
    toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    toggle.setStyleSheet("QPushButton { text-align: left; border: none; background: transparent;"
                         " color: #FFC468; padding: 2px; }")
    body = QWidget()
    inner = QVBoxLayout(body)
    inner.setContentsMargins(0, 0, 0, 0)
    inner.setSpacing(4)
    if spec["body"]:
        inner.addWidget(_label(spec["body"], 13))
    for text in spec["items"]:
        inner.addWidget(_label(f"•  {text}", 13))

    def apply(open_):
        toggle.setText(("▾  " if open_ else "▸  ") + spec["title"])
        body.setVisible(open_)

    state = {"open": bool(spec["expanded"])}

    def flip():
        state["open"] = not state["open"]
        apply(state["open"])

    toggle.clicked.connect(flip)
    apply(state["open"])
    layout.addWidget(toggle)
    layout.addWidget(body)
    return frame


def _button(view, spec):
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    button = QPushButton(spec["label"])
    button.setFont(make_font(12, True, 1.5))
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.clicked.connect(lambda: view._emit(spec["action"], spec["payload"]))
    row.addWidget(button)
    row.addStretch(1)
    return holder


BUILDERS = {
    "card": _card, "table": _table, "chart": _chart, "progress": _progress,
    "status": _status, "list": _list, "expandable": _expandable, "button": _button,
}
