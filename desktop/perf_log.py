"""Frame-rate and frame-time measurement for the orb (no Qt).

Real numbers only: every figure comes from frames that were actually drawn.
Stats are kept per "phase" (idle, thinking, generating, ...), so the FPS
before and during a response can be compared directly.

Turn logging on with the environment variable NEXUS_ORB_LOG=1 (CMD:
`set NEXUS_ORB_LOG=1` before `python -m desktop.main`). Lines go to the
"nexus.orb" logger, which prints to the console:

    orb[main] phase=generating frames=412 fps now=29.7 avg=29.4 min=24.1
              engine=12.8ms paint=3.4ms worst=41.0ms res=512 dpr=1.25
"""

import logging
import os
import time
from collections import deque
from dataclasses import dataclass

logger = logging.getLogger("nexus.orb")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

WINDOW = 60                 # recent frames used for "now"
REPORT_EVERY_S = 5.0


def logging_enabled():
    return os.environ.get("NEXUS_ORB_LOG", "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class PhaseTotals:
    frames: int = 0
    seconds: float = 0.0
    engine_ms: float = 0.0
    paint_ms: float = 0.0
    worst_interval_ms: float = 0.0
    slowest_fps: float = 0.0     # slowest one-second window

    def average_fps(self):
        return self.frames / self.seconds if self.seconds > 0 else 0.0

    def average_engine_ms(self):
        return self.engine_ms / self.frames if self.frames else 0.0

    def average_paint_ms(self):
        return self.paint_ms / self.frames if self.frames else 0.0


class FrameStats:
    """Rolling and per-phase frame statistics."""

    def __init__(self, label="orb", clock=time.perf_counter):
        self.label = label
        self._clock = clock
        self._recent = deque(maxlen=WINDOW)     # frame intervals in seconds
        self.phase = "idle"
        self.phases = {}
        self._second_start = None
        self._second_frames = 0
        self._engine_ms = 0.0
        self._paint_ms = 0.0
        self._last_report = clock()

    # -- recording ----------------------------------------------------

    def set_phase(self, phase):
        phase = str(phase or "idle")
        if phase == self.phase:
            return None
        previous = self.summary(self.phase)
        self.phase = phase
        self._recent.clear()
        self._second_start = None
        self._second_frames = 0
        return previous

    def frame(self, interval_s, engine_ms, paint_ms=None):
        """Record one drawn frame. `interval_s` is the time since the previous frame."""

        totals = self.phases.setdefault(self.phase, PhaseTotals())
        totals.frames += 1
        totals.seconds += interval_s
        totals.engine_ms += engine_ms
        if paint_ms is not None:
            totals.paint_ms += paint_ms
        totals.worst_interval_ms = max(totals.worst_interval_ms, interval_s * 1000.0)

        self._recent.append(interval_s)
        self._engine_ms += (engine_ms - self._engine_ms) * 0.1
        if paint_ms is not None:
            self._paint_ms += (paint_ms - self._paint_ms) * 0.1

        now = self._clock()
        if self._second_start is None:
            self._second_start = now
            self._second_frames = 0
        self._second_frames += 1
        if now - self._second_start >= 1.0:
            fps = self._second_frames / (now - self._second_start)
            if totals.slowest_fps == 0.0 or fps < totals.slowest_fps:
                totals.slowest_fps = fps
            self._second_start = now
            self._second_frames = 0

    # -- reading ------------------------------------------------------

    def current_fps(self):
        if not self._recent:
            return 0.0
        total = sum(self._recent)
        return len(self._recent) / total if total > 0 else 0.0

    def average_fps(self, phase=None):
        totals = self.phases.get(phase or self.phase)
        return totals.average_fps() if totals else 0.0

    @property
    def engine_ms(self):
        return self._engine_ms

    @property
    def paint_ms(self):
        return self._paint_ms

    def summary(self, phase=None, extra=""):
        phase = phase or self.phase
        totals = self.phases.get(phase)
        if not totals or totals.frames == 0:
            return f"{self.label} phase={phase}: no frames"
        text = (
            f"{self.label} phase={phase} frames={totals.frames} "
            f"fps avg={totals.average_fps():.1f} slowest-second={totals.slowest_fps:.1f} "
            f"engine={totals.average_engine_ms():.1f}ms paint={totals.average_paint_ms():.1f}ms "
            f"worst-frame={totals.worst_interval_ms:.0f}ms"
        )
        return f"{text} {extra}".strip()

    def report_due(self):
        now = self._clock()
        if now - self._last_report >= REPORT_EVERY_S:
            self._last_report = now
            return True
        return False

    def live_line(self, extra=""):
        return (
            f"{self.label} phase={self.phase} fps now={self.current_fps():.1f} "
            f"avg={self.average_fps():.1f} engine={self._engine_ms:.1f}ms "
            f"paint={self._paint_ms:.1f}ms {extra}"
        ).strip()
