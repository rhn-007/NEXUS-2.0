"""EntityView: the widget every screen places where the entity goes.

It shows the OpenGL entity. If OpenGL is unavailable (or fails while running,
or NEXUS_ENTITY_BACKEND=cpu is set) it shows the previous CPU orb instead, so
NEXUS always has a working visual. The two have the same small API, so the
start-up screen, Home and the companion do not care which one they got.
"""

import logging
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QOffscreenSurface, QOpenGLContext
from PySide6.QtWidgets import QVBoxLayout, QWidget

from desktop.entity.widget import EntityWidget, surface_format

logger = logging.getLogger(__name__)

_gl_ok = None


def gl_available():
    """True if an OpenGL 3.3 core context can be created here (probed once)."""
    global _gl_ok
    if _gl_ok is None:
        _gl_ok = False
        try:
            fmt = surface_format()
            surface = QOffscreenSurface()
            surface.setFormat(fmt)
            surface.create()
            context = QOpenGLContext()
            context.setFormat(fmt)
            if context.create() and context.makeCurrent(surface):
                got = context.format()
                _gl_ok = (got.majorVersion(), got.minorVersion()) >= (3, 3)
                context.doneCurrent()
            surface.destroy()
        except Exception as error:
            logger.warning("OpenGL probe failed: %s", error)
    return _gl_ok


class EntityView(QWidget):
    """One place on screen where the NEXUS entity is shown."""

    def __init__(self, parent=None, quality="balanced", transparent=False,
                 exact_pixels=False, label="entity"):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMinimumSize(160, 160)
        self._quality = quality
        self._transparent = transparent
        self._exact = exact_pixels
        self._label = label
        self._child = None
        self._legacy = False
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)

        forced_cpu = os.environ.get("NEXUS_ENTITY_BACKEND", "").strip().lower() == "cpu"
        if forced_cpu or not gl_available():
            self._use_legacy("CPU backend selected" if forced_cpu else "OpenGL 3.3 unavailable")
        else:
            self._use_gl()

    # ------------------------------------------------------------------ backends

    def _use_gl(self):
        child = EntityWidget(self, quality=self._quality, label=self._label)
        child.gl_failed.connect(self._on_gl_failed)
        self._install(child)

    def _use_legacy(self, reason=""):
        from desktop.orb_widget import OrbWidget       # the previous renderer, kept as fallback
        logger.warning("Entity: using the CPU orb (%s)", reason)
        quality = self._quality if self._quality in ("low", "balanced", "high", "companion") else "balanced"
        child = OrbWidget(self, quality=quality, transparent=self._transparent,
                          exact_pixels=self._exact, label=self._label)
        self._legacy = True
        self._install(child)

    def _install(self, child):
        if self._child is not None:
            self._layout.removeWidget(self._child)
            self._child.hide()
            self._child.deleteLater()
        self._child = child
        self._layout.addWidget(child)
        child.show()

    def _on_gl_failed(self, message):
        if not self._legacy:
            state = self.state()
            self._use_legacy(message)
            self._child.set_state(state)

    @property
    def backend(self):
        return "cpu" if self._legacy else "opengl"

    # ------------------------------------------------------------------ API

    def set_state(self, state):
        self._child.set_state(state)

    def state(self):
        return self._child.state()

    def set_level(self, level):
        self._child.set_level(level)

    def set_boot(self, value, immediate=False):
        if self._legacy:
            self._child.set_boot(value)
        else:
            self._child.set_boot(value, immediate)

    def pulse(self, strength=0.6):
        self._child.pulse(strength)

    def success(self):
        if self._legacy:
            self._child.pulse(0.9)
        else:
            self._child.success()

    def set_quality(self, quality):
        self._quality = quality
        self._child.set_quality(quality)

    @property
    def quality(self):
        return self._child.quality

    @property
    def measured_fps(self):
        return self._child.measured_fps

    @property
    def stats(self):
        return self._child.stats
