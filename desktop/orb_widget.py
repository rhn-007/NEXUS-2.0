"""Qt widget that shows the NEXUS energy orb.

The picture itself is produced by desktop.orb_engine (numpy light buffer with
bloom). This widget only owns the animation timer, hands the engine its state
and real audio level, and paints the finished frame.

    orb = OrbWidget()
    orb.set_state("thinking")      # idle | listening | thinking | speaking |
                                   # researching | error
    orb.set_level(0.4)             # real microphone / Piper loudness, 0..1
    orb.set_quality("high")        # low | balanced | high | companion
"""

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QWidget

from desktop import perf_log
from desktop.orb_engine import MAX_RES, MIN_RES, QUALITY, VALID_STATES, OrbEngine


class OrbWidget(QWidget):
    """Animated energy orb. Pauses itself while hidden or minimised."""

    VALID_STATES = set(VALID_STATES)

    def __init__(self, parent=None, quality="balanced", transparent=False,
                 exact_pixels=False, label="orb"):
        """
        exact_pixels=True renders at the widget's real size in device pixels
        (used by the companion): no scaling, so no blur at any display scale.
        """
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMinimumSize(160, 160)

        self._transparent = bool(transparent)
        self._exact = bool(exact_pixels)
        self._dpr = 1.0
        self._frames_since_dpr_check = 0
        self._stats = perf_log.FrameStats(label)
        self._log_perf = perf_log.logging_enabled()
        self._paint_ms = 0.0
        self._state = "idle"
        self._level = 0.0
        self._boot = 1.0
        self._last_tick = time.perf_counter()
        self._frame_ms = 0.0
        self._fps = 0.0

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._advance)

        self._install_engine(quality)

    # ------------------------------------------------------------------
    # Engine management
    # ------------------------------------------------------------------

    def _wanted_resolution(self):
        """Device pixels the widget covers, in steps of 4 (what the engine needs)."""

        if not self._exact:
            return None
        self._dpr = max(1.0, float(self.devicePixelRatioF()))
        side = int(min(self.width(), self.height()) * self._dpr)
        side -= side % 4
        return max(MIN_RES, min(MAX_RES, side))

    def _install_engine(self, quality):
        self._engine = OrbEngine(quality, transparent=self._transparent,
                                 res=self._wanted_resolution())
        self._engine.set_state(self._state)
        self._engine.set_level(self._level)
        self._engine.set_boot(self._boot, immediate=True)
        self._image_format = (QImage.Format.Format_ARGB32_Premultiplied
                              if self._transparent else QImage.Format.Format_RGB32)
        self._image = self._make_image()
        self._timer.setInterval(max(10, int(1000 / self._engine.fps)))
        self._last_tick = time.perf_counter()

    def _make_image(self):
        # The image points at the engine's buffer (no copy). The engine is kept
        # alive by self._engine and refills the buffer in place every frame.
        frame = self._engine.frame
        height, width = frame.shape[0], frame.shape[1]
        image = QImage(frame.data, width, height, width * 4, self._image_format)
        if self._exact:
            # Tell Qt the image is already in device pixels: drawn 1:1.
            image.setDevicePixelRatio(self._dpr)
        return image

    def _sync_resolution(self):
        """Re-render at the right size if the widget or the display scale changed."""

        wanted = self._wanted_resolution()
        if wanted is not None and abs(wanted - self._engine.res) >= 4:
            self._install_engine(self._engine.quality)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._exact:
            self._sync_resolution()

    def set_quality(self, quality):
        quality = quality if quality in QUALITY else "balanced"
        if quality == self._engine.quality:
            return
        self._install_engine(quality)
        self.update()

    @property
    def quality(self):
        return self._engine.quality

    # ------------------------------------------------------------------
    # State and audio
    # ------------------------------------------------------------------

    def set_state(self, state):
        state = str(state or "idle").lower()
        self._state = state if state in self.VALID_STATES else "idle"
        self._engine.set_state(self._state)
        finished = self._stats.set_phase(self._state)
        if finished and self._log_perf and "no frames" not in finished:
            perf_log.logger.info("%s -> %s | %s", self._state, "phase ended", finished)

    def state(self):
        return self._state

    def set_level(self, level):
        self._level = max(0.0, min(1.0, float(level)))
        self._engine.set_level(self._level)

    def set_boot(self, value):
        """Power-up level 0..1 (1.0 = the normal running orb)."""
        self._boot = max(0.0, min(1.0, float(value)))
        self._engine.set_boot(self._boot)

    def pulse(self, strength=0.6):
        """Send one ring of light out from the core."""
        self._engine.emit_pulse(strength)

    @property
    def measured_fps(self):
        """Frames per second actually being produced (0 while paused)."""
        return self._fps

    @property
    def stats(self):
        """Rolling and per-phase FPS / frame-time statistics (perf_log.FrameStats)."""
        return self._stats

    # ------------------------------------------------------------------
    # Animation loop
    # ------------------------------------------------------------------

    def showEvent(self, event):
        super().showEvent(event)
        self._last_tick = time.perf_counter()
        self._timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()
        self._fps = 0.0

    def _advance(self):
        started = time.perf_counter()
        dt = started - self._last_tick
        self._last_tick = started
        self._engine.step(dt)
        self._engine.render()
        self._image = self._make_image()
        self.update()
        spent = time.perf_counter() - started
        self._frame_ms += (spent * 1000.0 - self._frame_ms) * 0.1
        if dt > 0:
            self._fps += (1.0 / dt - self._fps) * 0.1
            self._stats.frame(dt, spent * 1000.0, self._paint_ms)

        if self._exact:
            # The window may have been dragged onto a display with another scale.
            self._frames_since_dpr_check += 1
            if self._frames_since_dpr_check >= 30:
                self._frames_since_dpr_check = 0
                if abs(self.devicePixelRatioF() - self._dpr) > 0.01:
                    self._sync_resolution()

        if self._log_perf and self._stats.report_due():
            perf_log.logger.info(self._stats.live_line(
                f"res={self._engine.res} dpr={self.devicePixelRatioF():.2f}"))

    def paintEvent(self, event):
        began = time.perf_counter()
        painter = QPainter(self)
        if not self._transparent:
            # Light adds to the dark background instead of covering it.
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)

        if self._exact:
            # 1:1: the image is exactly the device pixels it covers, so it is
            # copied without any scaling or filtering.
            logical_w = self._image.width() / self._dpr
            logical_h = self._image.height() / self._dpr
            painter.drawImage(QPointF((self.width() - logical_w) / 2.0,
                                      (self.height() - logical_h) / 2.0),
                              self._image)
        else:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            side = float(min(self.width(), self.height()))
            target = QRectF((self.width() - side) / 2.0,
                            (self.height() - side) / 2.0, side, side)
            painter.drawImage(target, self._image)
        painter.end()
        self._paint_ms += ((time.perf_counter() - began) * 1000.0 - self._paint_ms) * 0.1
