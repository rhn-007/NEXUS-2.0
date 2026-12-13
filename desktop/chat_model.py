"""State of the Assistant conversation (no Qt).

The page draws from this; the worker feeds it. Keeping the rules here means
they can be tested: what a streaming message looks like, how Stop and errors
are recorded, what Regenerate re-asks, and how fast text reaches the screen.
"""

import time
from dataclasses import dataclass, field
from datetime import datetime

USER, ASSISTANT, SYSTEM = "user", "assistant", "system"

STREAMING = "streaming"
DONE = "done"
STOPPED = "stopped"          # the user pressed Stop; partial text kept
INTERRUPTED = "interrupted"  # the connection dropped; partial text kept
ERROR = "error"

STOPPED_NOTE = "(Generation stopped.)"
CUT_OFF_PREFIX = "(The reply was cut off"


def clock_label(when=None):
    """HH:MM for a message header. `when` may be a datetime or an ISO string."""

    if isinstance(when, str):
        try:
            when = datetime.fromisoformat(when)
            if when.tzinfo is not None:
                when = when.astimezone()
        except ValueError:
            when = None
    return (when or datetime.now()).strftime("%H:%M")


@dataclass
class ChatMessage:
    role: str
    text: str = ""
    status: str = DONE
    stamp: str = field(default_factory=clock_label)
    voice: bool = False
    number: int = 0

    @property
    def streaming(self):
        return self.status == STREAMING


class ChatLog:
    """The messages of the conversation on screen."""

    def __init__(self):
        self.messages = []
        self._counter = 0

    def _add(self, message):
        self._counter += 1
        message.number = self._counter
        self.messages.append(message)
        return message

    def clear(self):
        self.messages.clear()

    def add_user(self, text, voice=False, stamp=None):
        return self._add(ChatMessage(USER, str(text), DONE, stamp or clock_label(), voice))

    def add_system(self, text, status=ERROR):
        return self._add(ChatMessage(SYSTEM, str(text), status))

    def add_loaded(self, role, text, stamp=None):
        """A message restored from the stored transcript."""
        return self._add(ChatMessage(role, str(text), DONE, stamp or clock_label()))

    # -- streaming ----------------------------------------------------

    def current(self):
        """The assistant message that is still being written, if any."""
        if self.messages and self.messages[-1].streaming:
            return self.messages[-1]
        return None

    def begin_assistant(self):
        """Start a (so far empty) streaming reply. At most one at a time."""
        existing = self.current()
        if existing is not None:
            return existing
        return self._add(ChatMessage(ASSISTANT, "", STREAMING))

    def append(self, piece):
        message = self.current()
        if message is None:
            message = self.begin_assistant()
        message.text += str(piece)
        return message

    def finish(self, final_text, failed=False):
        """
        Close the streaming reply. `final_text` is what the assistant returned.
        The status is worked out from it, so Stop, a dropped connection and an
        error are each shown as what they were.
        """
        message = self.current() or self.begin_assistant()
        final = str(final_text or "")

        if final.strip() == STOPPED_NOTE:
            message.status = STOPPED
            if not message.text.strip():
                message.text = ""
        elif final.startswith(CUT_OFF_PREFIX):
            message.status = INTERRUPTED
        elif failed:
            message.status = ERROR
            message.text = message.text or final
        else:
            message.status = DONE
            # Streaming shows raw model text; the finished reply has the
            # response style applied, so it replaces the streamed text.
            message.text = final or message.text

        return message

    # -- regenerate ---------------------------------------------------

    def last_user_text(self):
        for message in reversed(self.messages):
            if message.role == USER:
                return message.text
        return None

    def can_regenerate(self):
        if not self.messages or self.current() is not None:
            return False
        return self.last_user_text() is not None

    def last_assistant(self):
        for message in reversed(self.messages):
            if message.role == ASSISTANT:
                return message
        return None

    def drop_last_reply(self):
        """Remove the last assistant message from the screen (Regenerate)."""
        while self.messages and self.messages[-1].role != USER:
            self.messages.pop()


class PieceCoalescer:
    """
    Collects streamed pieces and hands them on at most every `interval`
    seconds, so the interface is not flooded with one signal per token.
    """

    def __init__(self, interval=0.05, clock=time.monotonic):
        self.interval = interval
        self._clock = clock
        self._parts = []
        self._last = None

    def add(self, piece):
        """Returns the text to send now, or "" if it should wait."""
        self._parts.append(str(piece))
        now = self._clock()
        if self._last is None or now - self._last >= self.interval:
            self._last = now
            return self.flush()
        return ""

    def flush(self):
        text = "".join(self._parts)
        self._parts.clear()
        return text

    def reset(self):
        self._parts.clear()
        self._last = None
