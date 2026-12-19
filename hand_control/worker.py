"""Background hand-recognition worker for NEXUS.

The worker owns its camera and MediaPipe tracker on a dedicated thread. It
publishes lightweight snapshots for the UI to poll; it never creates windows
or performs keyboard, mouse, or desktop actions.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from .activation import ActivationStatus, GestureActivation
from .gesture_recognizer import Gesture, GestureDetection, GestureRecognizer
from .runtime import GestureStabilizer, recognize_result
from .tracker import HandTracker
from .protocol import HandWorkerSnapshot


def _open_camera():
    """Open the configured camera, preferring DirectShow on Windows."""
    import cv2

    from . import config

    camera = cv2.VideoCapture(config.CAMERA_INDEX, cv2.CAP_DSHOW)
    if not camera.isOpened():
        camera.release()
        camera = cv2.VideoCapture(config.CAMERA_INDEX)

    if not camera.isOpened():
        camera.release()
        raise RuntimeError(
            f"Unable to open camera index {config.CAMERA_INDEX}."
        )

    camera.set(cv2.CAP_PROP_FRAME_WIDTH, config.FRAME_WIDTH)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
    return camera


class HandControlWorker:
    """Capture and recognize gestures away from the NEXUS UI thread.

    UI code should call :meth:`start` and :meth:`stop`, then poll the
    read-only :attr:`snapshot` property from its own timer. The worker owns
    all camera/tracker cleanup and exposes no desktop-control interface.
    """

    def __init__(
        self,
        *,
        camera_factory: Callable | None = None,
        tracker_factory: Callable | None = None,
        recognizer: GestureRecognizer | None = None,
        stabilizer: GestureStabilizer | None = None,
        activation: GestureActivation | None = None,
    ):
        self._camera_factory = camera_factory or _open_camera
        self._tracker_factory = tracker_factory or HandTracker
        self._recognizer = recognizer or GestureRecognizer()
        self._stabilizer = stabilizer or GestureStabilizer(required_frames=2)
        self._activation = activation or GestureActivation()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshot = HandWorkerSnapshot(
            detections=(),
            activation=ActivationStatus(
                active=False,
                prompt="HAND CONTROL DISABLED - hold PEACE 2s to activate",
                hold_progress=0.0,
            ),
            fps=0.0,
            hands_detected=0,
            running=False,
        )

    @property
    def snapshot(self) -> HandWorkerSnapshot:
        """Return the latest immutable worker snapshot."""
        with self._lock:
            return self._snapshot

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        """Start the worker; raise if an earlier worker is still stopping."""
        if self.is_running:
            raise RuntimeError("Hand-control worker is already running.")

        self._stop_event.clear()
        self._activation.reset()
        self._stabilizer.reset()
        with self._lock:
            self._snapshot = HandWorkerSnapshot(
                detections=(),
                activation=ActivationStatus(
                    active=False,
                    prompt="HAND CONTROL DISABLED - hold PEACE 2s to activate",
                    hold_progress=0.0,
                ),
                fps=0.0,
                hands_detected=0,
                running=True,
            )

        self._thread = threading.Thread(
            target=self._run,
            name="NEXUS-HandControl",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float | None = 5.0) -> bool:
        """Request shutdown and wait; return False if the thread is still busy."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout cannot be negative.")
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False

        thread.join(timeout)
        return not thread.is_alive()

    def _publish(self, snapshot: HandWorkerSnapshot) -> None:
        with self._lock:
            self._snapshot = snapshot

    def _run(self) -> None:
        camera = None
        tracker = None
        error = None
        fps = 0.0
        previous_time = time.perf_counter()

        try:
            camera = self._camera_factory()
            tracker = self._tracker_factory()

            while not self._stop_event.is_set():
                success, frame = camera.read()
                if not success or frame is None:
                    if not self._stop_event.is_set():
                        error = "Camera frame could not be read."
                    break

                result = tracker.detect(frame)
                raw_pairs = recognize_result(result, self._recognizer)
                stable = self._stabilizer.update(
                    [detection for _, detection in raw_pairs]
                )
                status = self._activation.update(stable)
                pointer_candidates = {}
                for (hand, _), detection in zip(raw_pairs, stable):
                    if (
                        detection.handedness in {"Right", "Left"}
                        and detection.gesture in {Gesture.TWO_FINGER_CURSOR, Gesture.PINCH}
                    ):
                        tip = hand.points[8]
                        pointer_candidates[detection.handedness] = (
                            min(1.0, max(0.0, tip.x)),
                            min(1.0, max(0.0, tip.y)),
                        )
                pointer_handedness = (
                    "Right" if "Right" in pointer_candidates
                    else "Left" if "Left" in pointer_candidates
                    else None
                )
                pointer_position = (
                    pointer_candidates.get(pointer_handedness)
                    if pointer_handedness else None
                )

                now = time.perf_counter()
                elapsed = now - previous_time
                previous_time = now
                if elapsed > 0:
                    instantaneous = 1.0 / elapsed
                    fps = instantaneous if fps == 0.0 else (
                        0.9 * fps + 0.1 * instantaneous
                    )

                self._publish(
                    HandWorkerSnapshot(
                        detections=tuple(stable),
                        activation=status,
                        fps=fps,
                        hands_detected=len(raw_pairs),
                        running=True,
                        pointer_position=pointer_position,
                        pointer_handedness=pointer_handedness,
                    )
                )

        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            self._activation.reset()
            self._stabilizer.reset()
            if tracker is not None:
                try:
                    tracker.close()
                except Exception as exc:
                    error = error or f"Tracker cleanup failed: {exc}"
            if camera is not None:
                try:
                    camera.release()
                except Exception as exc:
                    error = error or f"Camera cleanup failed: {exc}"

            previous = self.snapshot
            self._publish(
                HandWorkerSnapshot(
                    detections=(),
                    activation=ActivationStatus(
                        active=False,
                        prompt="HAND CONTROL DISABLED",
                        hold_progress=0.0,
                    ),
                    fps=previous.fps,
                    hands_detected=0,
                    running=False,
                    error=error,
                )
            )
