"""The five workspaces: Home, Assistant, Research, Memory and Settings.

Every control on these pages does something real, and every value shown comes
from NEXUS itself (its state, its SQLite data, the PC) or is empty.
"""

import html
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from desktop import data_access
from desktop.assistant_page import AssistantPage  # noqa: F401  (re-exported)
from desktop.hud_widgets import ReadoutPanel, ResponsePanel
from desktop.entity import EntityView
from desktop.theme import AMBER, GOLD, make_font, rgba


def _page_title(text, subtitle=""):
    """Title block used at the top of every workspace."""
    box = QVBoxLayout()
    box.setSpacing(2)
    title = QLabel(text)
    title.setFont(make_font(22, True, 7.0))
    title.setStyleSheet("color: rgb(255, 196, 110);")
    box.addWidget(title)
    if subtitle:
        sub = QLabel(subtitle)
        sub.setFont(make_font(11, False, 2.6))
        sub.setStyleSheet("color: rgb(150, 118, 76);")
        box.addWidget(sub)
    return box


def _small_label(text):
    label = QLabel(text)
    label.setFont(make_font(11, False, 2.4))
    label.setStyleSheet("color: rgb(150, 118, 76);")
    return label


# ----------------------------------------------------------------------
# Home
# ----------------------------------------------------------------------

class HomePage(QWidget):
    """The orb, flanked by live readouts, with the latest reply underneath."""

    LEFT_KEYS = ("CORE", "MICROPHONE", "VOICE", "RESEARCH")
    RIGHT_KEYS = ("LANGUAGE MODEL", "MEMORY ENTRIES", "RENDERING", "INPUT")

    def __init__(self, quality="balanced", parent=None):
        super().__init__(parent)
        self.orb = EntityView(self, quality=quality, label="entity[home]")
        self.left = ReadoutPanel(self.LEFT_KEYS, align_right=False, parent=self)
        self.right = ReadoutPanel(self.RIGHT_KEYS, align_right=True, parent=self)

        self.caption = QLabel("STANDING BY", self)
        self.caption.setFont(make_font(18, True, 9.0))
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption.setStyleSheet("color: rgb(255, 190, 100);")

        self.response = ResponsePanel(self)
        self.response.changed.connect(self._layout_children)

        self._decor = None
        self._decor_key = None
        self._orb_centre = QPointF(0, 0)
        self._orb_side = 0

    def set_response(self, text):
        self.response.set_text(text)

    # -- layout ------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_children()

    def _layout_children(self):
        width, height = self.width(), self.height()
        if width < 50 or height < 50:
            return

        reserved = 0
        if self.response.isVisible():
            reserved = self.response.preferred_height() + 16

        usable = max(160, height - reserved - 44)
        side = int(min(width * 0.70, usable * 1.12))
        centre_x = width / 2.0
        centre_y = (height - reserved) / 2.0 - 14

        self.orb.setGeometry(int(centre_x - side / 2), int(centre_y - side / 2), side, side)
        self._orb_centre = QPointF(centre_x, centre_y)
        self._orb_side = side

        caption_y = min(centre_y + side * 0.44, height - reserved - 40)
        self.caption.setGeometry(int(centre_x - 260), int(caption_y), 520, 32)

        panel_w = 174
        reach = side * 0.46
        left_x = max(8, int(centre_x - reach - panel_w - 12))
        right_x = min(width - panel_w - 8, int(centre_x + reach + 12))
        panel_h = 250
        panel_y = int(centre_y - panel_h / 2)
        self.left.setGeometry(left_x, panel_y, panel_w, panel_h)
        self.right.setGeometry(right_x, panel_y, panel_w, panel_h)

        if reserved:
            panel_width = int(min(940, width - 80))
            self.response.setGeometry(
                int((width - panel_width) / 2),
                height - self.response.preferred_height() - 8,
                panel_width,
                self.response.preferred_height())

        self._decor = None
        self.update()

    # -- decoration ----------------------------------------------------------

    def _build_decor(self, ratio):
        pixmap = QPixmap(max(1, int(self.width() * ratio)),
                         max(1, int(self.height() * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cx, cy = self._orb_centre.x(), self._orb_centre.y()
        side = float(self._orb_side)

        def circle(radius, alpha, width=1.0):
            painter.setPen(QPen(rgba(AMBER, alpha), width))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), radius, radius)

        circle(side * 0.455, 46)
        circle(side * 0.215, 22)

        painter.setPen(QPen(rgba(AMBER, 62), 1))
        for index in range(180):
            angle = math.radians(index * 2)
            inner = side * 0.462
            outer = side * (0.478 if index % 10 == 0 else 0.469)
            painter.drawLine(
                QPointF(cx + math.cos(angle) * inner, cy + math.sin(angle) * inner),
                QPointF(cx + math.cos(angle) * outer, cy + math.sin(angle) * outer))

        painter.setPen(QPen(rgba(AMBER, 125), 2))
        radius = side * 0.495
        # Layered orbital instrument rings frame the entity without competing
        # with its particle silhouette.
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(-18)
        painter.setPen(QPen(rgba(GOLD, 48), 1.0))
        painter.drawEllipse(QRectF(-side * 0.56, -side * 0.19,
                                   side * 1.12, side * 0.38))
        painter.rotate(54)
        painter.setPen(QPen(rgba(AMBER, 34), 1.0))
        painter.drawEllipse(QRectF(-side * 0.54, -side * 0.15,
                                   side * 1.08, side * 0.30))
        painter.restore()
        painter.setPen(QPen(rgba(GOLD, 72), 1))
        for angle in (0, 90, 180, 270):
            a = math.radians(angle)
            x1 = cx + math.cos(a) * side * 0.505
            y1 = cy + math.sin(a) * side * 0.505
            x2 = cx + math.cos(a) * side * 0.535
            y2 = cy + math.sin(a) * side * 0.535
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        arc_rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
        for start in (35, 125, 215, 305):
            painter.drawArc(arc_rect, int(start * 16), int(26 * 16))

        painter.end()
        return pixmap

    def paintEvent(self, event):
        if self._orb_side <= 0:
            return
        ratio = self.devicePixelRatioF()
        key = (self.width(), self.height(), self._orb_side, ratio)
        if self._decor is None or self._decor_key != key:
            self._decor = self._build_decor(ratio)
            self._decor_key = key
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._decor)
        painter.end()


# ----------------------------------------------------------------------
# Research
# ----------------------------------------------------------------------

class ResearchPage(QWidget):
    """Editorial research workspace backed by NEXUS's stored research records."""

    research_requested = Signal(str)

    PANEL = """
        QFrame {
            background: rgba(13, 19, 29, 218);
            border: 1px solid rgba(116, 137, 160, 38);
            border-radius: 12px;
        }
        QLabel { background: transparent; border: none; }
        QListWidget {
            background: transparent; border: none; outline: none;
            color: #F4E7D3; padding: 4px;
        }
        QListWidget::item {
            padding: 12px 10px; margin: 3px 0; border-radius: 8px;
            border: 1px solid transparent;
        }
        QListWidget::item:selected {
            background: rgba(255, 158, 65, 24);
            border: 1px solid rgba(255, 170, 80, 100);
            color: #FFE0B8;
        }
        QTextBrowser {
            background: transparent; border: none; color: #F4E7D3;
            selection-background-color: rgba(255, 160, 65, 90);
        }
        QLineEdit {
            background: rgba(7, 12, 20, 235);
            border: 1px solid rgba(255, 170, 80, 75);
            border-radius: 9px; padding: 12px 15px;
            color: #FFF4E3; selection-background-color: #B66B2B;
        }
        QPushButton {
            background: rgba(255, 158, 65, 22);
            border: 1px solid rgba(255, 170, 80, 110);
            border-radius: 8px; color: #FFD09A;
            padding: 9px 14px;
        }
        QPushButton:hover { background: rgba(255, 158, 65, 42); }
        QPushButton:disabled { color: #766B60; border-color: #38332E; }
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sessions = []
        self._busy = False
        self.setStyleSheet(self.PANEL)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 24, 38, 12)
        layout.setSpacing(15)

        head = QHBoxLayout()
        head.addLayout(_page_title("RESEARCH", "INTELLIGENCE  /  EVIDENCE  /  DISCOVERY"))
        head.addStretch(1)
        self.status = QLabel("●  READY")
        self.status.setFont(make_font(11, True, 2.0))
        self.status.setStyleSheet("color: #E8A45D; background: transparent;")
        head.addWidget(self.status, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(head)

        search_panel = QWidget()
        search_panel.setStyleSheet("background: rgba(20,27,38,190); border: 1px solid rgba(255,170,80,45); border-radius: 12px;")
        search_layout = QVBoxLayout(search_panel)
        search_layout.setContentsMargins(16, 13, 16, 13)
        search_layout.setSpacing(8)
        search_label = _small_label("START AN INVESTIGATION")
        search_layout.addWidget(search_label)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.topic = QLineEdit()
        self.topic.setFont(make_font(14))
        self.topic.setMinimumHeight(48)
        self.topic.setPlaceholderText("What would you like NEXUS to investigate?")
        self.topic.returnPressed.connect(self._start)
        row.addWidget(self.topic, 1)
        self.start_button = QPushButton("↗  START RESEARCH")
        self.start_button.setFont(make_font(11, True, 1.5))
        self.start_button.setMinimumHeight(48)
        self.start_button.setMinimumWidth(175)
        self.start_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.start_button.clicked.connect(self._start)
        row.addWidget(self.start_button)
        search_layout.addLayout(row)
        search_hint = QLabel("Enter a topic or question. NEXUS will use its available research tools and store the resulting investigation.")
        search_hint.setStyleSheet("color: #B59A75; font-size: 10px; background: transparent; border: none;")
        search_layout.addWidget(search_hint)
        layout.addWidget(search_panel)

        columns = QHBoxLayout()
        columns.setSpacing(14)

        history_panel = QWidget()
        history_panel.setStyleSheet("background: rgba(13,19,29,218); border: 1px solid rgba(116,137,160,38); border-radius: 12px;")
        history_layout = QVBoxLayout(history_panel)
        history_layout.setContentsMargins(14, 15, 14, 12)
        history_layout.setSpacing(10)
        history_header = QHBoxLayout()
        history_header.addWidget(_small_label("RESEARCH LIBRARY"))
        history_header.addStretch(1)
        self.session_count = QLabel("0")
        self.session_count.setStyleSheet("color: #E8A45D; font-weight: 600; background: transparent;")
        history_header.addWidget(self.session_count)
        history_layout.addLayout(history_header)
        self.list = QListWidget()
        self.list.setFont(make_font(11))
        self.list.currentRowChanged.connect(self._show_details)
        history_layout.addWidget(self.list, 1)
        columns.addWidget(history_panel, 2)

        report_panel = QWidget()
        report_panel.setStyleSheet("background: rgba(13,19,29,218); border: 1px solid rgba(116,137,160,38); border-radius: 12px;")
        report_layout = QVBoxLayout(report_panel)
        report_layout.setContentsMargins(18, 15, 18, 14)
        report_layout.setSpacing(10)
        report_head = QHBoxLayout()
        report_head.addWidget(_small_label("INVESTIGATION REPORT"))
        report_head.addStretch(1)
        self.report_state = QLabel("SELECT A SESSION")
        self.report_state.setStyleSheet("color: #B59A75; font-size: 9px; background: transparent;")
        report_head.addWidget(self.report_state)
        report_layout.addLayout(report_head)
        self.details = QTextBrowser()
        self.details.setFont(make_font(12))
        self.details.setOpenExternalLinks(True)
        self.details.setPlaceholderText("Select a saved investigation to inspect its summary, findings and sources.")
        report_layout.addWidget(self.details, 1)
        columns.addWidget(report_panel, 5)

        insight_panel = QWidget()
        insight_panel.setStyleSheet("background: rgba(13,19,29,218); border: 1px solid rgba(116,137,160,38); border-radius: 12px;")
        insight_layout = QVBoxLayout(insight_panel)
        insight_layout.setContentsMargins(14, 15, 14, 12)
        insight_layout.setSpacing(12)
        insight_layout.addWidget(_small_label("INTELLIGENCE SNAPSHOT"))
        self.metric_sessions = QLabel("—\nSESSIONS")
        self.metric_sessions.setStyleSheet("color: #F4C58D; font-size: 18px; font-weight: 600; background: transparent;")
        insight_layout.addWidget(self.metric_sessions)
        self.metric_findings = QLabel("—\nFINDINGS")
        self.metric_findings.setStyleSheet("color: #F2C17B; font-size: 18px; font-weight: 600; background: transparent;")
        insight_layout.addWidget(self.metric_findings)
        self.metric_sources = QLabel("—\nSOURCES")
        self.metric_sources.setStyleSheet("color: #E7A34E; font-size: 18px; font-weight: 600; background: transparent;")
        insight_layout.addWidget(self.metric_sources)
        insight_layout.addWidget(_small_label("SESSION STATUS"))
        self.selected_status = QLabel("No investigation selected")
        self.selected_status.setWordWrap(True)
        self.selected_status.setStyleSheet("color: #AAB6C5; background: transparent;")
        insight_layout.addWidget(self.selected_status)
        insight_layout.addStretch(1)
        self.refresh_button = QPushButton("↻  REFRESH LIBRARY")
        self.refresh_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.refresh_button.clicked.connect(self.refresh)
        insight_layout.addWidget(self.refresh_button)
        columns.addWidget(insight_panel, 2)

        layout.addLayout(columns, 1)
        self.summary = _small_label("RESEARCH HISTORY")
        layout.addWidget(self.summary)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def set_activity(self, researching):
        self.status.setText("●  INVESTIGATING" if researching else "●  READY")
        self.status.setStyleSheet(
            "color: #F5C17E; background: transparent;" if researching
            else "color: #E8A45D; background: transparent;")

    def set_busy(self, busy):
        self._busy = bool(busy)
        self.start_button.setEnabled(not busy)
        self.topic.setEnabled(not busy)
        if busy:
            self.set_activity(True)

    def _start(self):
        topic = self.topic.text().strip()
        if topic and not self._busy:
            self.topic.clear()
            self.research_requested.emit(f"research {topic}")

    def refresh(self):
        sessions = data_access.research_sessions()
        self.list.clear()
        self.details.clear()
        if sessions is None:
            self._sessions = []
            self.summary.setText("NO RESEARCH DATABASE YET")
            self.session_count.setText("0")
            self.metric_sessions.setText("0\nSESSIONS")
            self.metric_findings.setText("0\nFINDINGS")
            self.metric_sources.setText("0\nSOURCES")
            return
        self._sessions = sessions
        total_findings = 0
        total_sources = 0
        for session in sessions:
            when = str(session.get("completed_at") or session.get("created_at") or "")[:10]
            title = session.get("topic") or session.get("original_query") or "Untitled investigation"
            status = str(session.get("status") or "UNKNOWN").upper()
            findings = data_access.research_findings(session["id"]) or []
            sources = data_access.research_sources(session["id"]) or []
            total_findings += len(findings)
            total_sources += len(sources)
            meta = f'{status}  ·  {len(sources)} SOURCES  ·  {when or "DATE UNKNOWN"}'
            item = QListWidgetItem(f"{title}\n{meta}")
            self.list.addItem(item)
        self.session_count.setText(str(len(sessions)))
        self.metric_sessions.setText(f"{len(sessions)}\nSESSIONS")
        self.metric_findings.setText(f"{total_findings}\nFINDINGS")
        self.metric_sources.setText(f"{total_sources}\nSOURCES")
        self.summary.setText(f"{len(sessions)} STORED INVESTIGATIONS  ·  {total_findings} FINDINGS  ·  {total_sources} SOURCES")
        if sessions:
            self.list.setCurrentRow(0)
        else:
            self.selected_status.setText("No saved investigations yet. Start with a question above.")

    def _show_details(self, row):
        if row < 0 or row >= len(self._sessions):
            self.details.clear()
            self.report_state.setText("SELECT A SESSION")
            self.selected_status.setText("No investigation selected")
            return
        session = self._sessions[row]
        findings = data_access.research_findings(session["id"]) or []
        sources = data_access.research_sources(session["id"]) or []
        title = session.get("topic") or session.get("original_query") or "Untitled investigation"
        state = str(session.get("status") or "UNKNOWN").upper()
        parts = [
            f'<h2 style="color:#F2BC79;">{html.escape(str(title))}</h2>',
            f'<p style="color:#B59A75;">{html.escape(state)} &nbsp; · &nbsp; {html.escape(str(session.get("created_at") or "Date unavailable"))}</p>',
        ]
        summary = session.get("summary")
        if summary:
            parts.append(f'<h3 style="color:#E8C99F;">EXECUTIVE SUMMARY</h3><p>{html.escape(str(summary)).replace(chr(10), "<br>")}</p>')
        if findings:
            parts.append('<h3 style="color:#F2C17B;">KEY FINDINGS</h3><ol>')
            parts.extend(f'<li>{html.escape(str(f.get("claim") or ""))}</li>' for f in findings)
            parts.append("</ol>")
        if sources:
            parts.append('<h3 style="color:#E7A34E;">SOURCES & REFERENCES</h3><ul>')
            for source in sources:
                label = source.get("title") or source.get("url") or "Untitled source"
                url = str(source.get("url") or "")
                publisher = f' — {html.escape(str(source["publisher"]))}' if source.get("publisher") else ""
                safe_url = html.escape(url, quote=True)
                if url.startswith(("https://", "http://")):
                    parts.append(f'<li><a style="color:#FFC56F;" href="{safe_url}">{html.escape(str(label))}</a>{publisher}</li>')
                else:
                    parts.append(f'<li>{html.escape(str(label))}{publisher}</li>')
            parts.append("</ul>")
        if not summary and not findings and not sources:
            parts.append('<p style="color:#9AA7B5;">No report details have been stored for this session yet.</p>')
        self.details.setHtml("".join(parts))
        self.report_state.setText(state)
        self.selected_status.setText(f"{state} · {len(findings)} findings · {len(sources)} sources")


# ----------------------------------------------------------------------
# Memory
# ----------------------------------------------------------------------

class MemoryPage(QWidget):
    """Read-only view of what NEXUS remembers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 30, 60, 10)
        layout.setSpacing(16)

        head = QHBoxLayout()
        head.addLayout(_page_title("MEMORY", "WHAT NEXUS HAS LEARNED ABOUT YOU"))
        head.addStretch(1)
        self.counts = _small_label("")
        head.addWidget(self.counts, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.search = QLineEdit()
        self.search.setFont(make_font(14))
        self.search.setPlaceholderText("Search memory ...")
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.search, 1)
        refresh = QPushButton("REFRESH")
        refresh.setFont(make_font(12, True, 2.0))
        refresh.setFixedHeight(40)
        refresh.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh)
        layout.addLayout(row)

        self.list = QListWidget()
        self.list.setFont(make_font(14))
        layout.addWidget(self.list, 1)

        self.note = _small_label("")
        layout.addWidget(self.note)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        facts = data_access.memory_facts()
        totals = data_access.summary_counts()
        self.list.clear()
        self._rows = []

        def shown(value):
            return "--" if value is None else str(value)

        self.counts.setText(
            f'FACTS {shown(totals["facts"])}   |   KNOWLEDGE {shown(totals["knowledge"])}'
            f'   |   RESEARCH {shown(totals["research"])}   |   CONVERSATION LOG {shown(totals["conversations"])}')

        if facts is None:
            self.note.setText("NO MEMORY DATABASE YET")
            return

        for fact in facts:
            text = f'{fact["key"]}\n{fact["value"]}'
            self._rows.append(text.lower())
            self.list.addItem(QListWidgetItem(text))
        self.note.setText(
            f"SHOWING {len(facts)} MOST RECENT FACTS  |  READ-ONLY" if facts
            else "NO FACTS STORED YET")
        self._filter(self.search.text())

    def _filter(self, text):
        needle = str(text or "").strip().lower()
        for index in range(self.list.count()):
            self.list.item(index).setHidden(
                bool(needle) and needle not in self._rows[index])


# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------

class SettingsPage(QWidget):
    """Settings that take effect immediately, plus read-only system information."""

    quality_changed = Signal(str)
    companion_changed = Signal(str)
    fullscreen_requested = Signal()

    QUALITY_CHOICES = (
        ("Low  -  lightest on the CPU", "low"),
        ("Balanced", "balanced"),
        ("High  -  sharpest orb", "high"),
    )
    COMPANION_CHOICES = (
        ("Show when the main window is minimised", "minimised"),
        ("Always show", "always"),
        ("Off", "off"),
    )

    def __init__(self, quality="balanced", companion="minimised", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 30, 60, 10)
        layout.setSpacing(18)
        layout.addLayout(_page_title("SETTINGS", "INTERFACE AND SYSTEM"))

        layout.addWidget(_small_label("ORB QUALITY"))
        self.quality = QComboBox()
        self.quality.setFont(make_font(13))
        for text, value in self.QUALITY_CHOICES:
            self.quality.addItem(text, value)
        self.quality.setCurrentIndex(max(0, self.quality.findData(quality)))
        self.quality.currentIndexChanged.connect(
            lambda _i: self.quality_changed.emit(self.quality.currentData()))
        layout.addWidget(self.quality, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addWidget(_small_label("FLOATING COMPANION ORB"))
        self.companion = QComboBox()
        self.companion.setFont(make_font(13))
        for text, value in self.COMPANION_CHOICES:
            self.companion.addItem(text, value)
        self.companion.setCurrentIndex(max(0, self.companion.findData(companion)))
        self.companion.currentIndexChanged.connect(
            lambda _i: self.companion_changed.emit(self.companion.currentData()))
        layout.addWidget(self.companion, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addWidget(_small_label("WINDOW"))
        self.fullscreen = QPushButton("TOGGLE FULLSCREEN  (F11)")
        self.fullscreen.setFont(make_font(12, True, 2.0))
        self.fullscreen.setFixedHeight(40)
        self.fullscreen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fullscreen.clicked.connect(self.fullscreen_requested.emit)
        layout.addWidget(self.fullscreen, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addSpacing(10)
        layout.addWidget(_small_label("SYSTEM INFORMATION"))
        self.info = ReadoutPanel(("LANGUAGE MODEL", "VOICE MODEL", "DATABASE", "ORB RENDERING"))
        layout.addWidget(self.info)
        layout.addStretch(1)

    def set_info(self, key, text):
        self.info.set_value(key, text)


# The neural memory workspace replaces the earlier list-only implementation.
from desktop.memory_network import MemoryPage as MemoryPage  # noqa: E402,F401
