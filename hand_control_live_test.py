"""Backend-only live camera test for NEXUS hand control.

Run from the repository root with the dedicated hand environment:

    D:\\NEXUS_MODELS\\hand_control\\venv\\Scripts\\python.exe hand_control_live_test.py

It starts the normal hand worker and only displays what it recognises. No
mouse or keyboard action is ever performed. Press Q or Escape in the preview,
close the window, or press Ctrl+C here to stop.
"""

from __future__ import annotations

import threading
import time

import cv2

from hand_control import config
from hand_control.worker import HandControlWorker

WINDOW = "NEXUS - Hand Backend Live Test"
EVENT_SECONDS = 2.0


class LivePreview:
    """Draw worker output; runs on the worker's own thread."""

    def __init__(self):
        self.events: list[tuple[float, str]] = []
        self.done = threading.Event()
        self._shown = False

    def __call__(self, frame, pairs, snapshot) -> bool:
        now = time.monotonic()
        for name in snapshot.motion_events + snapshot.two_hand_events:
            self.events.append((now, name))
            print(f"EVENT: {name}")
        if snapshot.activation.event:
            print(f"ACTIVATION: {snapshot.activation.event}")
        self.events = [e for e in self.events if now - e[0] < EVENT_SECONDS]

        height, width = frame.shape[:2]
        labels = []
        for hand, detection in pairs:
            points = [(int(p.x * width), int(p.y * height)) for p in hand.points]
            for start, end in HandControlWorker.CONNECTIONS:
                cv2.line(frame, points[start], points[end], (50, 220, 100), 2)
            x, y = points[0]
            if not config.MIRROR_FRAMES:
                x = width - x
            labels.append((
                f"{detection.handedness}: {detection.gesture.value}",
                (max(5, x - 60), min(height - 8, y + 22)),
            ))
        if not config.MIRROR_FRAMES:
            frame = cv2.flip(frame, 1)  # show a mirror view; text stays readable
        for text, origin in labels:
            self._text(frame, text, origin)

        state = "ACTIVE" if snapshot.activation.active else "DISABLED"
        lines = [
            f"{state}  hold {snapshot.activation.hold_progress:.0%}  "
            f"FPS {snapshot.fps:.0f}  hands {snapshot.hands_detected}",
            f"Mirror: {'on' if config.MIRROR_FRAMES else 'off'}   Q/Esc to quit",
            "EVENTS: " + (", ".join(name for _, name in self.events) or "none"),
        ]
        if snapshot.error:
            lines.append(f"ERROR: {snapshot.error}")
        for index, line in enumerate(lines):
            self._text(frame, line, (10, 24 + 26 * index))

        cv2.imshow(WINDOW, frame)
        key = cv2.waitKey(1) & 0xFF
        closed = self._shown and cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1
        self._shown = True
        if key in (ord("q"), 27) or closed:
            self.done.set()
        return self.done.is_set()

    @staticmethod
    def _text(frame, text, origin):
        for color, thickness in (((0, 0, 0), 4), ((255, 255, 255), 1)):
            cv2.putText(frame, text, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                        color, thickness, cv2.LINE_AA)


def main() -> int:
    preview = LivePreview()

    def listener(frame, pairs, snapshot):
        stop = preview(frame, pairs, snapshot)
        if stop:
            cv2.destroyAllWindows()
        return stop

    worker = HandControlWorker(frame_listener=listener)
    print("Starting hand worker (recognition only; no desktop actions)...")
    worker.start()
    try:
        while worker.is_running:
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("Stopping...")
    finally:
        stopped = worker.stop(timeout=5.0)
        error = worker.snapshot.error
        if error:
            print(f"Worker error: {error}")
        print("Camera released." if stopped else "Worker did not stop in time.")
    return 1 if error else 0


if __name__ == "__main__":
    raise SystemExit(main())
