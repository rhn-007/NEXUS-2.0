"""Background hand-recognition worker for NEXUS.

The worker owns its camera and MediaPipe tracker on a dedicated thread. It
publishes lightweight snapshots and can optionally show a diagnostic preview.
It never performs desktop actions.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Callable

from . import config
from .activation import ActivationStatus, GestureActivation
from .camera_lock import CameraLock
from .gesture_recognizer import Gesture, GestureRecognizer
from .latest_frame import LatestFrameCamera
from .pipeline import HandPipeline
from .runtime import GestureStabilizer
from .tracker import HandTracker
from .protocol import HandWorkerSnapshot
from .trajectory import TrajectoryEncoder


def _open_camera():
    import cv2
    camera = cv2.VideoCapture(config.CAMERA_INDEX, cv2.CAP_DSHOW)
    if not camera.isOpened():
        camera.release()
        camera = cv2.VideoCapture(config.CAMERA_INDEX)
    if not camera.isOpened():
        camera.release()
        raise RuntimeError(f"Unable to open camera index {config.CAMERA_INDEX}.")
    # Keep the capture queue short so slow inference does not make the
    # pointer act on frames that are already stale. Backends that do not
    # support this property simply ignore the request.
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, config.FRAME_WIDTH)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, config.FRAME_HEIGHT)
    # Not every backend honours the buffer size, so also drain it continuously.
    return LatestFrameCamera(camera, retry_seconds=config.CAMERA_RETRY_SECONDS)


class HandControlWorker:
    """Capture and recognize gestures away from the NEXUS UI thread."""

    CONNECTIONS = (
        (0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7),
        (7, 8), (5, 9), (9, 10), (10, 11), (11, 12), (12, 13),
        (13, 14), (14, 15), (15, 16), (16, 17), (17, 18),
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
        frame_listener: Callable | None = None,
    ):
        self._camera_factory = camera_factory or _open_camera
        self._tracker_factory = tracker_factory or HandTracker
        self._pipeline = HandPipeline(
            recognizer=recognizer, stabilizer=stabilizer, activation=activation
        )
        self._camera_lock = CameraLock() if camera_factory is None else None
        self._frame_listener = frame_listener
        self.debug_preview = bool(debug_preview)
        self._preview_encoder = TrajectoryEncoder()
        self._preview_path = []
        self._preview_was_drawing = False
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._lifecycle_lock = threading.Lock()
        self._sequence = 0
        self._consumed = 0
        self._pending_motion: list[str] = []
        self._pending_two_hand: list[str] = []
        self._pending_activation: str | None = None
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
        with self._lifecycle_lock:
            if self.is_running:
                raise RuntimeError("Hand-control worker is already running.")
            self._stop_event.clear()
            self._pipeline.reset()
            self._preview_path = []
            self._preview_was_drawing = False
            with self._lock:
                self._consumed = self._sequence
                self._pending_motion.clear()
                self._pending_two_hand.clear()
                self._pending_activation = None
                self._snapshot = self._idle_snapshot(running=True)
            self._thread = threading.Thread(
                target=self._run, name="NEXUS-HandControl", daemon=True
            )
            self._thread.start()

    @staticmethod
    def _idle_snapshot(*, running, fps=0.0, error=None) -> HandWorkerSnapshot:
        return HandWorkerSnapshot(
            detections=(),
            activation=ActivationStatus(
                active=False,
                prompt="HAND CONTROL DISABLED - hold PEACE 2s to activate",
                hold_progress=0.0,
            ),
            fps=fps,
            hands_detected=0,
            running=running,
            error=error,
        )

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
        with self._changed:
            self._sequence += 1
            self._snapshot = replace(snapshot, sequence=self._sequence)
            self._pending_motion.extend(snapshot.motion_events)
            self._pending_two_hand.extend(snapshot.two_hand_events)
            if snapshot.activation.event:
                self._pending_activation = snapshot.activation.event
            self._changed.notify_all()

    def next_snapshot(self, timeout: float | None = None) -> HandWorkerSnapshot | None:
        with self._changed:
            if not self._changed.wait_for(
                lambda: self._sequence > self._consumed, timeout
            ):
                return None
            snapshot = self._snapshot
            activation = snapshot.activation
            if self._pending_activation:
                activation = replace(activation, event=self._pending_activation)
            snapshot = replace(
                snapshot,
                activation=activation,
                motion_events=tuple(self._pending_motion),
                two_hand_events=tuple(self._pending_two_hand),
            )
            self._consumed = self._sequence
            self._pending_motion.clear()
            self._pending_two_hand.clear()
            self._pending_activation = None
            return snapshot

    def _draw_debug_preview(self, frame, raw_pairs, stable, status, fps, motion_events=()):
        import cv2
        height, width = frame.shape[:2]
        right_is_drawing = False
        for (hand, _), detection in zip(raw_pairs, stable):
            side = detection.handedness
            color = (50, 220, 100) if side == "Right" else (255, 180, 50)
            points = [(int(point.x * width), int(point.y * height)) for point in hand.points]
            for start, end in self.CONNECTIONS:
                cv2.line(frame, points[start], points[end], color, 2, cv2.LINE_AA)
            for point in points:
                cv2.circle(frame, point, 3, color, -1, cv2.LINE_AA)
            gesture = detection.gesture.value.replace("_", " ").upper()
            label = f"{side}: {gesture} ({detection.confidence:.2f})"
            cv2.putText(frame, label, (points[0][0], max(24, points[0][1] - 12)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)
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
            path_pixels = [(int(x * width), int(y * height)) for x, y in self._preview_path]
            for start, end in zip(path_pixels, path_pixels[1:]):
                cv2.line(frame, start, end, (0, 190, 255), 3, cv2.LINE_AA)
            sequence = self._preview_encoder.encode(self._preview_path)
            cv2.putText(frame, f"DRAW PATH: {sequence or 'keep drawing'}",
                        (12, height - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.58,
                        (0, 190, 255), 2, cv2.LINE_AA)
        active = status.active
        state_color = (50, 220, 100) if active else (0, 170, 255)
        lines = [
            f"FPS: {fps:.1f}    Hands: {len(raw_pairs)}",
            status.prompt,
            "EVENTS: " + (", ".join(motion_events).upper() if motion_events else "none"),
            "SPATIAL DEBUG: VIRTUAL PANELS ONLY",
            "Q / ESC: stop live debug",
        ]
        for index, line in enumerate(lines):
            y = 28 + index * 30
            cv2.putText(frame, line, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.58,
                        state_color if index == 1 else (245, 245, 245), 2, cv2.LINE_AA)
        window_name = "NEXUS - LIVE HAND CONTROL DEBUG"
        cv2.imshow(window_name, frame)
        self._make_preview_click_through(cv2, window_name)
        return cv2.waitKey(1) & 0xFF

    @staticmethod
    def _make_preview_click_through(cv2, window_name):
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
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0,
                                0x0001 | 0x0002 | 0x0010 | 0x0040)
        except Exception:
            pass

    def _reopen_camera(self, camera, fps):
        """Replace a dead camera, retrying until it returns or stop is requested.

        Returns ``(camera, None)``, or ``(None, error)`` when stopping. The
        pipeline was already reset, so activation starts again from scratch.
        """
        error = "Camera disconnected. Waiting for it to return."
        try:
            camera.release()
        except Exception:
            pass                      # a vanished device may refuse to close
        self._publish(self._idle_snapshot(running=True, fps=fps, error=error))
        while not self._stop_event.wait(config.CAMERA_REOPEN_SECONDS):
            if self.debug_preview:    # keep Q / ESC working while disconnected
                import cv2
                if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                    self._stop_event.set()
                    break
            try:
                return self._camera_factory(), None
            except Exception:
                continue
        return None, error

    def _run(self) -> None:
        camera = tracker = None
        error = None
        fps = 0.0
        failures = 0
        previous_time = time.perf_counter()
        try:
            if self._camera_lock is not None:
                self._camera_lock.acquire()
            camera = self._camera_factory()
            tracker = self._tracker_factory()
            while not self._stop_event.is_set():
                success, frame = camera.read()
                if not success or frame is None:
                    failures += 1
                    error = "Camera frame could not be read."
                    self._pipeline.reset()
                    self._publish(self._idle_snapshot(running=True, fps=fps, error=error))
                    if failures >= config.MAX_CAMERA_READ_FAILURES:
                        camera, error = self._reopen_camera(camera, fps)
                        if camera is None:
                            break
                        failures = 0
                        continue
                    self._stop_event.wait(config.CAMERA_RETRY_SECONDS)
                    continue
                failures, error = 0, None
                if config.MIRROR_FRAMES:
                    import cv2
                    frame = cv2.flip(frame, 1)
                shape = getattr(frame, "shape", None)
                if shape is not None and shape[0]:
                    self._pipeline.set_aspect_ratio(shape[1] / shape[0])
                captured = getattr(camera, "captured_at", None) or time.perf_counter()
                result = tracker.detect(frame)
                output = self._pipeline.process(result, now=time.monotonic())
                now = time.perf_counter()
                elapsed = now - previous_time
                previous_time = now
                if elapsed > 0:
                    instantaneous = 1.0 / elapsed
                    fps = instantaneous if fps == 0.0 else (0.9 * fps + 0.1 * instantaneous)
                self._publish(HandWorkerSnapshot(
                    detections=output.detections,
                    activation=output.activation,
                    fps=fps,
                    hands_detected=len(output.hands),
                    running=True,
                    pointer_position=output.pointer_position,
                    pointer_handedness=output.pointer_handedness,
                    hand_positions=output.hand_positions,
                    hand_angles=output.hand_angles,
                    diamond_points=output.diamond_points,
                    motion_events=output.motion_events,
                    two_hand_events=output.two_hand_events,
                    timestamp=captured,
                ))
                raw_pairs = list(zip(output.hands, output.detections))
                if self._frame_listener is not None and self._frame_listener(frame, raw_pairs, self.snapshot):
                    break
                if self.debug_preview:
                    key = self._draw_debug_preview(
                        frame, raw_pairs, output.detections, output.activation,
                        fps, output.motion_events + output.two_hand_events,
                    )
                    if key in (ord("q"), 27):
                        self._stop_event.set()
                        break
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            self._pipeline.reset()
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
            if self._camera_lock is not None:
                self._camera_lock.release()
            if self.debug_preview:
                try:
                    import cv2
                    cv2.destroyWindow("NEXUS - LIVE HAND CONTROL DEBUG")
                except Exception:
                    pass
            self._publish(self._idle_snapshot(running=False, fps=self.snapshot.fps, error=error))
