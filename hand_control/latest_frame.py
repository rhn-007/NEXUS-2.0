"""Always hand the tracker the newest camera frame, never a queued one."""
from __future__ import annotations

import threading
import time


class LatestFrameCamera:
    """Read a camera on its own thread and keep only the most recent frame.

    Offers the ``read``/``release`` part of ``cv2.VideoCapture``. The reader
    thread is the only one that touches the camera, including releasing it.
    """

    def __init__(self, camera, *, retry_seconds=0.05, read_timeout=1.0):
        self._camera = camera
        self._retry_seconds = retry_seconds
        self._read_timeout = read_timeout
        self._changed = threading.Condition()
        self._stop = threading.Event()
        self._result = (False, None, None)
        self._sequence = self._taken = 0
        self.captured_at = None      # perf_counter time of the last frame returned
        self._thread = threading.Thread(
            target=self._run, name="NEXUS-HandCamera", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            while not self._stop.is_set():
                try:
                    success, frame = self._camera.read()
                except Exception:
                    success, frame = False, None
                with self._changed:
                    self._result = (success, frame, time.perf_counter())
                    self._sequence += 1
                    self._changed.notify_all()
                if not success:
                    self._stop.wait(self._retry_seconds)
        finally:
            self._camera.release()

    def read(self):
        """Block until a frame newer than the previous one arrives."""
        with self._changed:
            if not self._changed.wait_for(
                    lambda: self._sequence > self._taken, self._read_timeout):
                return False, None
            self._taken = self._sequence
            success, frame, self.captured_at = self._result
            return success, frame

    def release(self):
        self._stop.set()
        self._thread.join(2.0)
