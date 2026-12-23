"""Background hand-recognition worker for NEXUS.

The worker owns its camera and MediaPipe tracker on a dedicated thread. It
publishes lightweight snapshots and can optionally show a diagnostic preview.
It never performs desktop actions.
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
from .trajectory import TrajectoryEncoder
from .motion_recognizer import SwipeRecognizer
from .two_hand_recognizer import TwoHandRecognizer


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
        raise RuntimeError(f"Unable to open camera index {config.CAMERA_INDEX}.")
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, config.FRAME_WIDTH)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
    return camera


class HandControlWorker:
    """Capture and recognize gestures away from the NEXUS UI thread."""

    CONNECTIONS = (
        (0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7),
        (7, 8), (5, 9), (9, 10), (10, 11), (11, 12), (12, 13),
        (13, 14), (14, 15), (15, 16), (13, 17), (17, 18),
        (18, 19), (19, 20), (0, 17),
    )

    def __init__(
        self,
        *,
        camera_factory: Callable | None = None,
        tracker_factory: Callable | None = None,
        recognizer: GestureRecognizer | None = None,
        stabilizer: GestureStabilizer | None = None,
        activation: GestureActivation | None = None,
        debug_preview: bool = False,
    ):
        self._camera_factory = camera_factory or _open_camera
        self._tracker_factory = tracker_factory or HandTracker
        self._recognizer = recognizer or GestureRecognizer()
        self._stabilizer = stabilizer or GestureStabilizer(required_frames=2)
        self._activation = activation or GestureActivation()
        self._swipe_recognizer = SwipeRecognizer()
        self._two_hand_recognizer = TwoHandRecognizer()
        self.debug_preview = bool(debug_preview)
        self._preview_encoder = TrajectoryEncoder()
        self._preview_path = []
        self._preview_was_drawing = False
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
        with self._lock:
            return self._snapshot

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            raise RuntimeError("Hand-control worker is already running.")
        self._stop_event.clear()
        self._activation.reset()
        self._stabilizer.reset()
        self._swipe_recognizer.reset()
        self._two_hand_recognizer.reset()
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
            target=self._run, name="NEXUS-HandControl", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float | None = 5.0) -> bool:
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

    def _draw_debug_preview(self, frame, raw_pairs, stable, status, fps, motion_events=()):
        import cv2

        height, width = frame.shape[:2]
        right_is_drawing = False
        for (hand, _), detection in zip(raw_pairs, stable):
            side = detection.handedness
            color = (50, 220, 100) if side == "Right" else (255, 180, 50)
            points = [
                (int(point.x * width), int(point.y * height))
                for point in hand.points
            ]
            for start, end in self.CONNECTIONS:
                cv2.line(frame, points[start], points[end], color, 2, cv2.LINE_AA)
            for point in points:
                cv2.circle(frame, point, 3, color, -1, cv2.LINE_AA)
            gesture = detection.gesture.value.replace("_", " ").upper()
            label = f"{side}: {gesture} ({detection.confidence:.2f})"
            cv2.putText(
                frame, label, (points[0][0], max(24, points[0][1] - 12)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA,
            )
            if side == "Right" and detection.gesture is Gesture.POINT:
                if not self._preview_was_drawing:
                    self._preview_path = []
                self._preview_was_drawing = True
                right_is_drawing = True
                tip = hand.points[8]
                self._preview_path.append((tip.x, tip.y))
                if len(self._preview_path) > 160:
                    self._preview_path.pop(0)

        if not right_is_drawing:
            self._preview_was_drawing = False
        if self._preview_path:
            path_pixels = [
                (int(x * width), int(y * height))
                for x, y in self._preview_path
            ]
            for start, end in zip(path_pixels, path_pixels[1:]):
                cv2.line(frame, start, end, (0, 190, 255), 3, cv2.LINE_AA)
            sequence = self._preview_encoder.encode(self._preview_path)
            path_label = f"DRAW PATH: {sequence or 'keep drawing'}"
            cv2.putText(
                frame, path_label, (12, height - 18),
                cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 190, 255), 2, cv2.LINE_AA,
            )

        active = status.active
        state_color = (50, 220, 100) if active else (0, 170, 255)
        lines = [
            f"FPS: {fps:.1f}    Hands: {len(raw_pairs)}",
            status.prompt,
            "SWIPE: " + (", ".join(motion_events).upper() if motion_events else "none"),
            "LIVE DEBUG: REAL MOUSE ACTIONS ENABLED",
            "Q / ESC: stop live debug",
        ]
        for index, line in enumerate(lines):
            y = 28 + index * 30
            cv2.putText(
                frame, line, (12, y), cv2.FONT_HERSHEY_SIMPLEX,
                0.58, state_color if index == 1 else (245, 245, 245),
                2, cv2.LINE_AA,
            )
        window_name = "NEXUS - LIVE HAND CONTROL DEBUG"
        cv2.imshow(window_name, frame)
        self._make_preview_click_through(cv2, window_name)
        return cv2.waitKey(1) & 0xFF

    @staticmethod
    def _make_preview_click_through(cv2, window_name):
        """Keep the debug overlay visible without stealing focus or clicks."""
        try:
            import ctypes

            hwnd = cv2.getWindowHandle(window_name)
            if not hwnd:
                return
            user32 = ctypes.windll.user32
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long.restype = ctypes.c_ssize_t
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            set_long.restype = ctypes.c_ssize_t
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            ex_style = get_long(hwnd, -20)
            ex_style |= 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080
            set_long(hwnd, -20, ex_style)
            user32.SetLayeredWindowAttributes(hwnd, 0, 220, 0x00000002)
            user32.SetWindowPos(
                hwnd, -1, 0, 0, 0, 0,
                0x0001 | 0x0002 | 0x0010 | 0x0040,
            )
        except Exception:
            pass

    def _run(self) -> None:
        camera = tracker = None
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
                frame_now = time.perf_counter()
                self._swipe_recognizer.reset_missing_hands(
                    hand.handedness for hand, _ in raw_pairs
                )
                motion_events = tuple(
                    event.value for hand, _ in raw_pairs
                    if (event := self._swipe_recognizer.update(hand, now=frame_now))
                )
                two_hand_events = self._two_hand_recognizer.update(
                    [hand for hand, _ in raw_pairs], stable, now=frame_now
                )
                pointer_candidates = {}
                for (hand, _), detection in zip(raw_pairs, stable):
                    if (
                        detection.handedness in {"Right", "Left"}
                        and detection.gesture in {
                            Gesture.TWO_FINGER_CURSOR, Gesture.PINCH, Gesture.POINT
                        }
                    ):
                        tip = hand.points[8]
                        pointer_candidates[detection.handedness] = (
                            min(1.0, max(0.0, tip.x)),
                            min(1.0, max(0.0, tip.y)),
                        )
                pointer_handedness = (
                    "Right" if "Right" in pointer_candidates
                    else "Left" if "Left" in pointer_candidates else None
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

                self._publish(HandWorkerSnapshot(
                    detections=tuple(stable),
                    activation=status,
                    fps=fps,
                    hands_detected=len(raw_pairs),
                    running=True,
                    pointer_position=pointer_position,
                    pointer_handedness=pointer_handedness,
                    motion_events=motion_events,
                    two_hand_events=two_hand_events,
                ))

                if self.debug_preview:
                    key = self._draw_debug_preview(
                        frame, raw_pairs, stable, status, fps, motion_events
                    )
                    if key in (ord("q"), 27):
                        self._stop_event.set()
                        break

        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            self._activation.reset()
            self._stabilizer.reset()
            self._swipe_recognizer.reset()
            self._two_hand_recognizer.reset()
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
            if self.debug_preview:
                try:
                    import cv2
                    cv2.destroyWindow("NEXUS - LIVE HAND CONTROL DEBUG")
                except Exception:
                    pass
            previous = self.snapshot
            self._publish(HandWorkerSnapshot(
                detections=(),
                activation=ActivationStatus(
                    active=False, prompt="HAND CONTROL DISABLED",
                    hold_progress=0.0,
                ),
                fps=previous.fps,
                hands_detected=0,
                running=False,
                error=error,
            ))
