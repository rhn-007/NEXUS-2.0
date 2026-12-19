"""Qt widget that shows the NEXUS entity (OpenGL).

All views (start-up screen, Home, companion) are instances of this widget and
all draw the one shared simulation, so they are the same entity in the same
state. The widget owns only what is per-view: the GL resources, the frame
timer, and the quality governor.

    view = EntityWidget(parent, quality="balanced")
    view.set_state("thinking")        # idle | listening | thinking | researching |
                                      # speaking | warning | error
    view.set_level(0.4)               # real microphone / Piper loudness, 0..1
    view.set_boot(0.5)                # power-up level 0..1
    view.pulse(0.6)                   # one ring of light from the core
    view.success()                    # task finished
"""

import logging
import time

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from desktop import perf_log
from desktop.entity import controller as entity_controller
from desktop.entity.renderer import QUALITY, EntityRenderer, RendererError, geometry

logger = logging.getLogger(__name__)

VALID_STATES = entity_controller.VALID_STATES
MAX_LEVELS = 4

# Adaptive quality: how long a slow / fast period must last before a step.
SLOW_SECONDS = 1.6
FAST_SECONDS = 10.0
MIN_DENSITY = 0.30


def surface_format():
    """The OpenGL format every entity view needs. Set it as the default before QApplication."""
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(0)
    fmt.setStencilBufferSize(0)
    fmt.setSamples(0)              # lines and points are anti-aliased in the shader
    fmt.setSwapInterval(0)         # the frame timer paces drawing; several windows never wait on vsync
    return fmt


class EntityWidget(QOpenGLWidget):
    """One view of the shared NEXUS entity."""

    gl_failed = Signal(str)        # OpenGL could not be set up: the host should fall back

    def __init__(self, parent=None, quality="balanced", label="entity", controller=None):
        super().__init__(parent)
        self.setFormat(surface_format())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMinimumSize(120, 120)

        self._controller = controller or entity_controller.shared()
        self._quality = quality if quality in QUALITY else "balanced"
        self._renderer = None
        self._failed = False
        self._density = 1.0
        self._levels = MAX_LEVELS
        self._slow_for = 0.0
        self._fast_for = 0.0
        self._last_paint = None
        self._fps = 0.0
        self._frame_ms = 0.0
        self._stats = perf_log.FrameStats(label)
        self._log_perf = perf_log.logging_enabled()
        self._phase = "idle"

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.update)
        self._apply_interval()

    # ------------------------------------------------------------------ public API

    def set_state(self, state):
        state = str(state or "idle").lower()
        self._controller.set_state(state)
        self._phase = self._controller.state
        self._stats.set_phase(self._phase)

    def state(self):
        return self._controller.state

    def set_level(self, level):
        self._controller.set_level(level)

    def set_boot(self, value, immediate=False):
        self._controller.set_boot(value, immediate)

    def pulse(self, strength=0.6):
        self._controller.pulse(strength)

    def success(self):
        self._controller.success()

    def set_quality(self, quality):
        quality = quality if quality in QUALITY else "balanced"
        if quality == self._quality:
            return
        self._quality = quality
        self._density = 1.0
        self._levels = MAX_LEVELS
        self._apply_interval()
        self.update()

    @property
    def quality(self):
        return self._quality

    @property
    def measured_fps(self):
        return self._fps

    @property
    def stats(self):
        return self._stats

    @property
    def density(self):
        """Current adaptive particle density (1.0 = the quality's full amount)."""
        return self._density

    @property
    def failed(self):
        return self._failed

    def render_image(self):
        """The current frame as a QImage (for screenshots and tests)."""
        return self.grabFramebuffer()

    # ------------------------------------------------------------------ pacing

    def _apply_interval(self):
        fps = QUALITY[self._quality]["fps"]
        self._timer.setInterval(max(8, int(1000 / fps) - 1))

    def showEvent(self, event):
        super().showEvent(event)
        if not self._failed:
            self._last_paint = None
            self._timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()
        self._fps = 0.0
        self._last_paint = None

    # ------------------------------------------------------------------ OpenGL

    def initializeGL(self):
        try:
            self._renderer = EntityRenderer(self.context())
            self._renderer.resize(*self._device_size(), MAX_LEVELS)
        except Exception as error:               # RendererError, driver errors, missing GL
            self._fail(f"{error.__class__.__name__}: {error}")
            return
        context = self.context()
        context.aboutToBeDestroyed.connect(self._release, Qt.ConnectionType.DirectConnection)

    def _fail(self, message):
        logger.warning("Entity renderer unavailable: %s", message)
        self._failed = True
        self._timer.stop()
        self._release()
        QTimer.singleShot(0, lambda: self.gl_failed.emit(message))

    def _release(self):
        renderer, self._renderer = self._renderer, None
        if renderer is not None:
            try:
                self.makeCurrent()
                renderer.destroy()
                self.doneCurrent()
            except Exception:
                pass

    def _device_size(self):
        ratio = self.devicePixelRatioF()
        return max(2, int(round(self.width() * ratio))), max(2, int(round(self.height() * ratio)))

    def resizeGL(self, width, height):
        if self._renderer is not None:
            try:
                self._renderer.resize(*self._device_size(), MAX_LEVELS)
            except Exception as error:
                self._fail(f"{error.__class__.__name__}: {error}")

    def paintGL(self):
        renderer = self._renderer
        if renderer is None:
            return
        began = time.perf_counter()
        try:
            self._controller.advance()
            snap = self._controller.snapshot()
            if renderer.size != self._device_size():
                renderer.resize(*self._device_size(), MAX_LEVELS)
            renderer.render(snap, self._quality, self._density * self._size_density(),
                            self._levels, self.defaultFramebufferObject(),
                            self.devicePixelRatioF())
        except Exception as error:
            self._fail(f"{error.__class__.__name__}: {error}")
            return
        self._after_frame(began)

    def _size_density(self):
        """Small views (the companion) need fewer particles for the same look."""
        side = min(self.width(), self.height())
        return max(0.45, min(1.0, side / 520.0))

    # ------------------------------------------------------------------ governor

    def _after_frame(self, began):
        now = time.perf_counter()
        work_ms = (now - began) * 1000.0
        self._frame_ms += (work_ms - self._frame_ms) * 0.1
        if self._last_paint is not None:
            dt = now - self._last_paint
            if 0 < dt < 1.0:
                self._fps += (1.0 / dt - self._fps) * 0.1
                self._stats.frame(dt, work_ms)
                self._govern(dt)
        self._last_paint = now
        if self._log_perf and self._stats.report_due():
            logger.info(self._stats.live_line(
                f"size={self.width()}x{self.height()} dpr={self.devicePixelRatioF():.2f} "
                f"density={self._density:.2f} levels={self._levels}"))

    def _govern(self, dt):
        """Lower particle density, then bloom levels, when frames run long; recover slowly.

        The core, the spherical silhouette and the main rings are never dropped.
        """
        target = 1.0 / QUALITY[self._quality]["fps"]
        if dt > target * 1.5:
            self._slow_for += dt
            self._fast_for = 0.0
        elif dt < target * 1.2:
            self._fast_for += dt
            self._slow_for = max(0.0, self._slow_for - dt)
        if self._slow_for >= SLOW_SECONDS:
            self._slow_for = 0.0
            if self._density > MIN_DENSITY + 0.01:
                self._density = max(MIN_DENSITY, self._density * 0.8)
            elif self._levels > 2:
                self._levels -= 1
        elif self._fast_for >= FAST_SECONDS:
            self._fast_for = 0.0
            if self._levels < MAX_LEVELS:
                self._levels += 1
            elif self._density < 1.0:
                self._density = min(1.0, self._density + 0.1)
