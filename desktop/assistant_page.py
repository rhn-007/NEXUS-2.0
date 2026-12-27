"""The Assistant workspace: a live, streaming conversation.

Messages are drawn from desktop.chat_model; assistant text is Markdown
(desktop.markdown_render) and may contain validated components
(desktop.genui / genui_render). While a reply streams, only the message being
written is redrawn, at the rate the worker hands text over (about 20 times a
second), so the rest of the interface and the orb are not disturbed.
"""

from PySide6.QtCore import QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from desktop import chat_model, genui
from desktop.genui_render import ComponentView
from desktop.markdown_render import COPY_SCHEME, render
from desktop.theme import make_font

CURSOR = "&nbsp;<span style='color:#FFB050'>▍</span>"
AT_BOTTOM_SLACK = 28            # pixels from the end that still count as "at the bottom"

STATUS_LABELS = {
    chat_model.STREAMING: "GENERATING",
    chat_model.STOPPED: "STOPPED",
    chat_model.INTERRUPTED: "INTERRUPTED",
    chat_model.ERROR: "ERROR",
}
STATUS_COLOURS = {
    chat_model.STREAMING: "#FFB050",
    chat_model.STOPPED: "#C9B592",
    chat_model.INTERRUPTED: "#FF9A3C",
    chat_model.ERROR: "#FF7A50",
}
WHO = {chat_model.USER: "YOU", chat_model.ASSISTANT: "NEXUS", chat_model.SYSTEM: "SYSTEM"}
WHO_COLOURS = {chat_model.USER: "#E6C9A0", chat_model.ASSISTANT: "#FFB050",
               chat_model.SYSTEM: "#FF7A50"}


def _small_button(text, tip=""):
    button = QPushButton(text)
    button.setFont(make_font(10, True, 1.8))
    button.setFixedHeight(24)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if tip:
        button.setToolTip(tip)
    return button


class FittedBrowser(QTextBrowser):
    """A QTextBrowser that grows to fit its text, so the page scrolls instead."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setOpenLinks(False)
        self.setFont(make_font(14))
        self.setStyleSheet("QTextBrowser { background: transparent; color: #EADFCB; }")
        self.document().documentLayout().documentSizeChanged.connect(self._fit)

    def _fit(self, size):
        self.setFixedHeight(int(size.height()) + 6)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.document().setTextWidth(self.viewport().width())

    def wheelEvent(self, event):
        event.ignore()          # let the page scroll


class MessageWidget(QFrame):
    """One message: header (who, time, status, copy), body, components."""

    copy_requested = Signal(str)
    regenerate_requested = Signal()
    action_requested = Signal(str, str)

    def __init__(self, message, parent=None):
        super().__init__(parent)
        self.message = message
        self._blocks = []
        self._shown = None          # (text, status) last drawn, to skip no-op redraws
        self._cursor_on = True
        self._component_host = None

        self.setObjectName("message")
        self.setStyleSheet(
            "QFrame#message { background: rgba(12, 14, 18, 150);"
            " border-left: 2px solid %s; border-radius: 4px; }" % WHO_COLOURS.get(message.role, "#FFB050"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 14, 10)
        layout.setSpacing(4)

        head = QHBoxLayout()
        who = QLabel(WHO.get(message.role, "NEXUS") + (" (VOICE)" if message.voice else ""))
        who.setFont(make_font(11, True, 2.6))
        who.setStyleSheet("color: %s;" % WHO_COLOURS.get(message.role, "#FFB050"))
        head.addWidget(who)
        self.stamp = QLabel(message.stamp)
        self.stamp.setFont(make_font(10, False, 1.5))
        self.stamp.setStyleSheet("color: #7d6a4a;")
        head.addWidget(self.stamp)
        self.status = QLabel("")
        self.status.setFont(make_font(10, True, 2.0))
        head.addWidget(self.status)
        head.addStretch(1)

        self.regenerate = _small_button("REGENERATE", "Ask the same question again")
        self.regenerate.clicked.connect(self.regenerate_requested.emit)
        self.regenerate.hide()
        head.addWidget(self.regenerate)
        self.copy = _small_button("COPY", "Copy this message")
        self.copy.clicked.connect(lambda: self.copy_requested.emit(self.copy_text()))
        head.addWidget(self.copy)
        layout.addLayout(head)

        self.layout_body = QVBoxLayout()
        self.layout_body.setSpacing(2)
        layout.addLayout(self.layout_body)

        self.browser = FittedBrowser()
        self.browser.anchorClicked.connect(self._link)
        self.layout_body.addWidget(self.browser)

        self.refresh()

    def copy_text(self):
        text = self.message.text
        if self.message.role == chat_model.ASSISTANT:
            return genui.strip_components(text) or text
        return text

    def _link(self, url):
        target = url.toString()
        if target.startswith(COPY_SCHEME + ":"):
            try:
                _language, code = self._blocks[int(target.split(":", 1)[1])]
            except (ValueError, IndexError):
                return
            self.copy_requested.emit(code)
        elif url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(QUrl(target))

    def set_regenerate_visible(self, visible):
        self.regenerate.setVisible(bool(visible) and self.message.role == chat_model.ASSISTANT)

    def set_cursor(self, on):
        if self.message.streaming and on != self._cursor_on:
            self._cursor_on = on
            self._shown = None
            self.refresh()

    def refresh(self):
        message = self.message
        key = (message.text, message.status, self._cursor_on)
        if key == self._shown:
            return
        self._shown = key

        label = STATUS_LABELS.get(message.status, "")
        self.status.setText(label)
        self.status.setStyleSheet("color: %s;" % STATUS_COLOURS.get(message.status, "#FFB050"))
        self.copy.setVisible(bool(message.text.strip()))

        if message.role != chat_model.ASSISTANT:
            import html
            colour = "#FF9A7A" if message.role == chat_model.SYSTEM else "#EADFCB"
            self.browser.setHtml(
                f'<div style="color:{colour};">{html.escape(message.text).replace(chr(10), "<br>")}</div>')
            return

        segments = genui.parse_message(message.text)
        text_parts = []
        components = []
        notices = []
        pending = False
        for kind, value in segments:
            if kind == genui.TEXT:
                text_parts.append(value)
            elif kind == genui.COMPONENT:
                components.append(value)
            elif kind == genui.NOTICE:
                notices.append(value)
            elif kind == genui.PENDING:
                pending = True

        body, self._blocks = render("\n".join(text_parts))
        if pending:
            body += "<p style='color:#96764C;'>preparing interface content ...</p>"
        for note in notices:
            body += f"<p style='color:#FF9A3C; font-size:12px;'>{note}</p>"
        if message.streaming and self._cursor_on:
            body += CURSOR
        if not body and message.streaming:
            body = "<span style='color:#96764C;'>thinking ...</span>" + (CURSOR if self._cursor_on else "")
        self.browser.setHtml(body)
        self.browser.setVisible(bool(body))
        self._set_components(components)

    def _set_components(self, components):
        signature = repr(components)
        if getattr(self, "_component_signature", None) == signature:
            return
        self._component_signature = signature
        if self._component_host is not None:
            self.layout_body.removeWidget(self._component_host)
            self._component_host.deleteLater()
            self._component_host = None
        if components:
            self._component_host = ComponentView(components)
            self._component_host.action_requested.connect(self.action_requested.emit)
            self.layout_body.addWidget(self._component_host)


class AssistantPage(QWidget):
    """Full conversation with streaming, Stop, Regenerate, history and copy."""

    stop_requested = Signal()
    regenerate_requested = Signal(str)       # the question to ask again
    new_chat_requested = Signal()
    history_requested = Signal()
    conversation_chosen = Signal(str)
    action_requested = Signal(str, str)      # generative-UI button -> window

    def __init__(self, parent=None):
        super().__init__(parent)
        self.log = chat_model.ChatLog()
        self._widgets = {}
        self._follow = True          # keep the view at the bottom while text arrives
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 30, 60, 10)
        layout.setSpacing(12)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("ASSISTANT")
        title.setFont(make_font(22, True, 7.0))
        title.setStyleSheet("color: rgb(255, 196, 110);")
        titles.addWidget(title)
        self.subtitle = QLabel("CONVERSATION")
        self.subtitle.setFont(make_font(11, False, 2.6))
        self.subtitle.setStyleSheet("color: rgb(150, 118, 76);")
        titles.addWidget(self.subtitle)
        head.addLayout(titles)
        head.addStretch(1)

        self.history_button = self._header_button("HISTORY", "Earlier conversations")
        self.history_button.clicked.connect(self.history_requested.emit)
        head.addWidget(self.history_button)
        self.new_button = self._header_button("NEW CHAT", "Start a new conversation (the old one is kept)")
        self.new_button.clicked.connect(self._new_chat)
        head.addWidget(self.new_button)
        self.clear_button = self._header_button("CLEAR", "Clear the screen and start a new conversation")
        self.clear_button.clicked.connect(self._clear)
        head.addWidget(self.clear_button)
        layout.addLayout(head)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self.holder = QWidget()
        self.holder.setStyleSheet("background: transparent;")
        self.column = QVBoxLayout(self.holder)
        self.column.setContentsMargins(0, 0, 8, 0)
        self.column.setSpacing(10)
        self.empty = QLabel("Nothing said yet. Type below, or hold the mic and speak.")
        self.empty.setFont(make_font(14))
        self.empty.setStyleSheet("color: #7d6a4a;")
        self.column.addWidget(self.empty)
        self.column.addStretch(1)
        self.scroll.setWidget(self.holder)
        layout.addWidget(self.scroll, 1)

        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(self._remember_position)
        bar.rangeChanged.connect(self._range_changed)

        self._blink = QTimer(self)
        self._blink.setInterval(550)
        self._blink.timeout.connect(self._blink_cursor)
        self._cursor_on = True

    def _header_button(self, text, tip):
        button = QPushButton(text)
        button.setFont(make_font(11, True, 2.0))
        button.setFixedHeight(32)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setToolTip(tip)
        return button

    # ------------------------------------------------------------------
    # Scrolling: follow new text only while the reader is at the bottom
    # ------------------------------------------------------------------

    def _at_bottom(self):
        bar = self.scroll.verticalScrollBar()
        return bar.value() >= bar.maximum() - AT_BOTTOM_SLACK

    def _remember_position(self, _value):
        self._follow = self._at_bottom()

    def _range_changed(self, _low, high):
        if self._follow:
            self.scroll.verticalScrollBar().setValue(high)

    def scroll_to_end(self):
        self._follow = True
        self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum())

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    def _widget_for(self, message):
        widget = self._widgets.get(message.number)
        if widget is None:
            widget = MessageWidget(message)
            widget.copy_requested.connect(self._copy)
            widget.regenerate_requested.connect(self._regenerate)
            widget.action_requested.connect(self.action_requested.emit)
            self._widgets[message.number] = widget
            self.column.insertWidget(self.column.count() - 1, widget)
            self.empty.hide()
        return widget

    def _refresh_controls(self):
        last = self.log.last_assistant()
        for number, widget in self._widgets.items():
            widget.set_regenerate_visible(
                last is not None and widget.message is last
                and not self._busy and self.log.can_regenerate()
                and not widget.message.streaming)

    def _copy(self, text):
        QGuiApplication.clipboard().setText(str(text))

    def add_user(self, text, spoken=False):
        message = self.log.add_user(text, voice=spoken)
        self._widget_for(message)
        self._follow = True
        self._refresh_controls()

    def add_assistant(self, text):
        """A finished reply that was not streamed."""
        message = self.log.add_loaded(chat_model.ASSISTANT, text)
        self._widget_for(message)
        self._refresh_controls()

    def add_error(self, text):
        message = self.log.add_system(text)
        self._widget_for(message)
        self._refresh_controls()

    # -- streaming ------------------------------------------------------

    def begin_stream(self):
        message = self.log.begin_assistant()
        self._widget_for(message)
        self._busy = True
        self._blink.start()
        self._refresh_controls()

    def append_stream(self, piece):
        message = self.log.append(piece)
        self._widget_for(message).refresh()

    def finish_stream(self, final_text, failed=False):
        """Close the streaming reply with what the assistant finally returned."""
        had_stream = self.log.current() is not None
        if not had_stream:
            if failed:
                self.add_error(final_text)
            else:
                self.add_assistant(final_text)
            return
        message = self.log.finish(final_text, failed=failed)
        widget = self._widget_for(message)
        widget._shown = None
        widget.refresh()
        self._blink.stop()
        self._busy = False
        self._refresh_controls()

    def streaming(self):
        return self.log.current() is not None

    def set_busy(self, busy):
        self._busy = bool(busy)
        if not busy:
            self._blink.stop()
        self._refresh_controls()

    def _blink_cursor(self):
        self._cursor_on = not self._cursor_on
        message = self.log.current()
        if message is not None:
            self._widgets[message.number].set_cursor(self._cursor_on)

    # ------------------------------------------------------------------
    # Conversation controls
    # ------------------------------------------------------------------

    def _regenerate(self):
        if self._busy or not self.log.can_regenerate():
            return
        question = self.log.last_user_text()
        # Take the old answer off the screen; the question stays.
        last = self.log.last_assistant()
        self.log.drop_last_reply()
        if last is not None:
            widget = self._widgets.pop(last.number, None)
            if widget is not None:
                self.column.removeWidget(widget)
                widget.deleteLater()
        self.regenerate_requested.emit(question)

    def _new_chat(self):
        if self._busy:
            return
        self.new_chat_requested.emit()

    def _clear(self):
        if self._busy or not self.log.messages:
            return
        answer = QMessageBox.question(
            self, "Clear conversation",
            "Clear this conversation from the screen and start a new one?\n"
            "The old conversation stays available under HISTORY.")
        if answer == QMessageBox.StandardButton.Yes:
            self.new_chat_requested.emit()

    def reset(self, subtitle="CONVERSATION"):
        """Empty the screen (new conversation or one being loaded)."""
        for widget in self._widgets.values():
            self.column.removeWidget(widget)
            widget.deleteLater()
        self._widgets.clear()
        self.log.clear()
        self.empty.show()
        self.subtitle.setText(subtitle)
        self._busy = False
        self._follow = True

    def load_transcript(self, rows, subtitle="CONVERSATION"):
        """Show stored messages (dicts with role, content, created_at)."""
        self.reset(subtitle)
        for row in rows:
            role = chat_model.ASSISTANT if row.get("role") == "assistant" else chat_model.USER
            message = self.log.add_loaded(role, row.get("content", ""),
                                          chat_model.clock_label(row.get("created_at")))
            self._widget_for(message)
        self._refresh_controls()
        QTimer.singleShot(0, self.scroll_to_end)

    def show_history(self, conversations, current_id):
        """Pop up the list of earlier conversations under the HISTORY button."""
        menu = QMenu(self)
        if not conversations:
            menu.addAction("No earlier conversations").setEnabled(False)
        for item in conversations:
            title = item["title"].replace("\n", " ")
            mark = "● " if item["id"] == current_id else ""
            action = menu.addAction(f"{mark}{title}  ({item['messages']})")
            action.triggered.connect(
                lambda _checked=False, cid=item["id"]: self.conversation_chosen.emit(cid))
        menu.exec(self.history_button.mapToGlobal(QPoint(0, self.history_button.height())))
