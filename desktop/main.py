"""Launch the NEXUS desktop interface.

Run from the repository root with:
    python -m desktop.main
"""

import os
import sys

from PySide6.QtGui import QFont, QSurfaceFormat
from PySide6.QtWidgets import QApplication

from desktop.entity import surface_format
from desktop.theme import apply_dark_palette
from desktop.window import NexusWindow


def raise_priority():
    """
    Run the interface slightly above normal priority on Windows, so the orb
    keeps its frame rate while Ollama is using the CPU for a response. Only
    the priority class changes; set NEXUS_NO_PRIORITY_BOOST=1 to turn it off.
    Experimental: its effect has not been measured on real hardware yet.
    """

    if sys.platform != "win32" or os.environ.get("NEXUS_NO_PRIORITY_BOOST", "").strip() == "1":
        return False

    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
        return bool(kernel32.SetPriorityClass(
            kernel32.GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


def main():
    raise_priority()
    # The entity is drawn with OpenGL; the format must be set before the QApplication exists.
    QSurfaceFormat.setDefaultFormat(surface_format())
    app = QApplication(sys.argv)
    app.setApplicationName("NEXUS")
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    # Dark before any window exists, so the first paint is never light.
    apply_dark_palette(app)
    window = NexusWindow()
    window.showFullScreen()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
