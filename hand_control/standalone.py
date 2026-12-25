"""Standalone NEXUS hand control: Windows and NEXUS panels together.

``--spatial-only`` keeps the earlier full-screen workspace that never sends
input to Windows.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading

from .host import HandIntelligence


def watch_parent(stream):
    """Event that is set when the parent sends "stop" or goes away."""
    closed = threading.Event()

    def read():
        for line in stream:
            if line.strip().casefold() == "stop":
                break
        closed.set()

    threading.Thread(target=read, name="NEXUS-HandParent", daemon=True).start()
    return closed


def run_ui(host, *, spatial_only, parent_closed=None) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from .spatial_view import ControlPanel, Overlay

    app = QApplication.instance() or QApplication([])
    overlay = Overlay(host, transparent=not spatial_only)
    panel = ControlPanel(host, overlay)
    if spatial_only:
        overlay.showFullScreen()
    else:
        overlay.setGeometry(app.primaryScreen().geometry())
        overlay.show()
    panel.show()
    panel.start()
    app.aboutToQuit.connect(host.stop)
    watcher = QTimer()
    if parent_closed is not None:
        watcher.timeout.connect(lambda: parent_closed.is_set() and panel.close())
        watcher.start(200)
    return app.exec()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="NEXUS two-hand control.")
    parser.add_argument("--preview", action="store_true",
                        help="show the camera/landmark diagnostic preview window")
    parser.add_argument("--spatial-only", action="store_true",
                        help="virtual panels only; never send input to Windows")
    parser.add_argument("--managed", action="store_true",
                        help=argparse.SUPPRESS)  # started by NEXUS
    args = parser.parse_args(argv)

    if os.name != "nt":
        print("NEXUS hand control is supported on Windows only.")
        return 2

    host = None
    try:
        host = HandIntelligence(windows=not args.spatial_only, preview=args.preview)
        closed = watch_parent(sys.stdin) if args.managed else None
        return run_ui(host, spatial_only=args.spatial_only, parent_closed=closed)
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        print(f"Hand control error: {type(error).__name__}: {error}")
        return 1
    finally:
        if host is not None and not host.stop():
            print("WARNING: Hand control did not stop cleanly.")


if __name__ == "__main__":
    raise SystemExit(main())
