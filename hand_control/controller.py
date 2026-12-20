"""Safe gesture-to-desktop action routing for NEXUS.

The camera worker only publishes recognition snapshots. This controller
applies activation, hand-side, pause, edge-trigger and confirmation rules,
then dispatches approved operations away from the UI thread.
"""

from __future__ import annotations

from queue import Empty, Full, Queue
import threading
import time

from .gesture_recognizer import Gesture
from .cursor import CursorMapper
from . import config


class HandControlController:
    """Translate stable gestures into a small, guarded desktop action allowlist.

    Controls:
      * TWO_FINGER_CURSOR: move the pointer with the right index fingertip while index and middle fingers are held together.
      * PINCH: one left-click per pinch, after a neutral/release pose.
      * OPEN_PALM: toggle pause/resume.
      * THUMBS_UP: confirm an existing pending desktop click after a hold.
      * PEACE/FIST: reserved for the activation state machine.

    All desktop calls run on this controller's own dispatch thread.
    """

    def __init__(
        self,
        desktop=None,
        *,
        confirm_hold_seconds: float = 0.8,
        move_hz: float = 30.0,
        smoothing_alpha: float = 0.35,
        maximum_smoothing_alpha: float = 0.92,
        cursor_deadzone: float = 0.002,
        cursor_mapper=None,
        clock=time.monotonic,
    ):
        if confirm_hold_seconds < 0:
            raise ValueError("confirm_hold_seconds cannot be negative.")
        if move_hz <= 0:
            raise ValueError("move_hz must be positive.")
        if not 0.0 < smoothing_alpha <= 1.0:
            raise ValueError("smoothing_alpha must be greater than 0 and at most 1.")
        if not smoothing_alpha <= maximum_smoothing_alpha <= 1.0:
            raise ValueError("maximum_smoothing_alpha must be >= smoothing_alpha and <= 1.")
        if not 0.0 <= cursor_deadzone < 0.1:
            raise ValueError("cursor_deadzone must be between 0 and 0.1.")
        if desktop is None:
            from tools.desktop import DesktopControlTool
            desktop = DesktopControlTool()

        self.desktop = desktop
        self.confirm_hold_seconds = float(confirm_hold_seconds)
        self._move_interval = 1.0 / float(move_hz)
        self.smoothing_alpha = float(smoothing_alpha)
        self.maximum_smoothing_alpha = float(maximum_smoothing_alpha)
        self.cursor_deadzone = float(cursor_deadzone)
        self.cursor_mapper = cursor_mapper or CursorMapper(
            left=config.CURSOR_CALIBRATION_LEFT,
            right=config.CURSOR_CALIBRATION_RIGHT,
            top=config.CURSOR_CALIBRATION_TOP,
            bottom=config.CURSOR_CALIBRATION_BOTTOM,
        )
        self._smoothed_position = None
        self._last_cursor_time = None
        self._clock = clock

        self._queue = Queue(maxsize=8)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._enabled = False
        self._latest_move = None
        self._paused = False
        self._last_gesture = None
        self._last_handedness = None
        self._pinch_armed = False
        self._last_cursor_position = None
        self._last_cursor_handedness = None
        self._thumbs_armed = False
        self._thumbs_started = None
        self.last_action = None
        self.last_error = None

    @property
    def paused(self):
        return self._paused

    @property
    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        """Start the isolated desktop-dispatch thread."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._reset_gesture_state(disable=True)
        self._thread = threading.Thread(
            target=self._dispatch_loop,
            name="NEXUS-HandActions",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float | None = 2.0) -> bool:
        """Disable actions and stop the dispatch thread."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout cannot be negative.")
        self._reset_gesture_state(disable=True)
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(timeout)
        return not thread.is_alive()

    def update(self, snapshot, now: float | None = None):
        """Consume one immutable worker snapshot; safe to call from a UI timer."""
        if (
            snapshot is None
            or not snapshot.running
            or snapshot.error
            or not snapshot.activation.active
        ):
            self._reset_gesture_state(disable=True)
            return

        with self._lock:
            was_enabled = self._enabled
            self._enabled = True
        if not was_enabled:
            # Activation itself establishes a fresh, intentional click session.
            self._pinch_armed = True
            self._last_handedness = next(
                (
                    item.handedness for item in snapshot.detections
                    if item.handedness in {"Right", "Left"}
                ),
                None,
            )

        by_side = {
            item.handedness: item
            for item in snapshot.detections
            if item.handedness in {"Right", "Left"}
        }
        action_hand = next(
            (
                by_side[side]
                for side in ("Right", "Left")
                if side in by_side
                and by_side[side].recognized
                and by_side[side].gesture not in {Gesture.PEACE, Gesture.FIST}
            ),
            None,
        )
        if action_hand is None:
            self._latest_move = None
            self._smoothed_position = None
            self._last_cursor_time = None
            self._last_gesture = None
            self._thumbs_armed = False
            self._thumbs_started = None
            if not snapshot.detections:
                # A genuinely lost hand requires a fresh release pose before
                # another click. UNKNOWN transition frames do not disarm it.
                self._last_handedness = None
                self._pinch_armed = False
                self._last_cursor_position = None
                self._last_cursor_handedness = None
            elif self._last_handedness is None:
                self._last_handedness = next(
                    (
                        item.handedness for item in snapshot.detections
                        if item.handedness in {"Right", "Left"}
                    ),
                    None,
                )
            return

        if self._last_handedness != action_hand.handedness:
            self._smoothed_position = None
            self._last_cursor_time = None
            self._last_gesture = None
            self._pinch_armed = False
            self._thumbs_armed = False
            self._thumbs_started = None

        gesture = action_hand.gesture
        now = self._clock() if now is None else float(now)

        if gesture is not Gesture.PINCH:
            self._pinch_armed = True
        if gesture is not Gesture.THUMBS_UP:
            self._thumbs_armed = True
            self._thumbs_started = None

        if gesture is Gesture.OPEN_PALM and self._last_gesture is not Gesture.OPEN_PALM:
            self._paused = not self._paused
            self._latest_move = None
            self._smoothed_position = None

        if self._paused:
            self._latest_move = None
            self._last_gesture = gesture
            self._last_handedness = action_hand.handedness
            return

        if (
            gesture is Gesture.TWO_FINGER_CURSOR
            and action_hand.handedness == "Right"
            and snapshot.pointer_position is not None
            and snapshot.pointer_handedness == action_hand.handedness
        ):
            target_x, target_y = self.cursor_mapper.map(*snapshot.pointer_position)
            self._last_cursor_position = self.cursor_mapper.map(*snapshot.pointer_position)
            self._last_cursor_handedness = action_hand.handedness
            if self._smoothed_position is None:
                self._smoothed_position = (target_x, target_y)
                self._last_cursor_time = now
            else:
                previous_x, previous_y = self._smoothed_position
                dx, dy = target_x - previous_x, target_y - previous_y
                distance = (dx * dx + dy * dy) ** 0.5
                elapsed = max(0.001, now - (self._last_cursor_time or now))
                speed = distance / elapsed
                speed_factor = min(1.0, speed / 1.5)
                alpha = self.smoothing_alpha + (
                    self.maximum_smoothing_alpha - self.smoothing_alpha
                ) * speed_factor
                if distance >= self.cursor_deadzone:
                    self._smoothed_position = (
                        previous_x + alpha * dx,
                        previous_y + alpha * dy,
                    )
                self._last_cursor_time = now
            self._latest_move = self._smoothed_position
        else:
            self._latest_move = None
            self._smoothed_position = None
            self._last_cursor_time = None

        if gesture is Gesture.PINCH and self._pinch_armed:
            click_position = (
                self._last_cursor_position
                if self._last_cursor_handedness == action_hand.handedness
                else (
                    self.cursor_mapper.map(*snapshot.pointer_position)
                    if snapshot.pointer_position is not None else None
                )
            )
            click_handedness = (
                self._last_cursor_handedness
                if self._last_cursor_handedness == action_hand.handedness
                else snapshot.pointer_handedness
            )
            if click_position is not None and click_handedness == action_hand.handedness:
                # Use the cursor position from before the fingers close; the
                # index tip shifts during a pinch and otherwise moves the target.
                self._enqueue(("click", click_position))
            self._pinch_armed = False

        if gesture is Gesture.THUMBS_UP and self._thumbs_armed:
            if self._thumbs_started is None:
                self._thumbs_started = now
            elif now - self._thumbs_started >= self.confirm_hold_seconds:
                self._enqueue(("confirm", None))
                self._thumbs_armed = False
                self._thumbs_started = None

        self._last_gesture = gesture
        self._last_handedness = action_hand.handedness

    def _reset_gesture_state(self, *, disable: bool):
        with self._lock:
            if disable:
                self._enabled = False
            self._latest_move = None
        self._smoothed_position = None
        self._last_cursor_time = None
        self._paused = False
        self._last_gesture = None
        self._last_handedness = None
        self._pinch_armed = False
        self._last_cursor_position = None
        self._last_cursor_handedness = None
        self._thumbs_armed = False
        self._thumbs_started = None
        while True:
            try:
                self._queue.get_nowait()
            except Empty:
                break

    def _enqueue(self, action):
        try:
            self._queue.put_nowait(action)
        except Full:
            self.last_error = "Hand action queue is full; the gesture was ignored."

    def _dispatch_loop(self):
        last_move = None
        last_move_time = 0.0
        while not self._stop_event.is_set():
            try:
                action, payload = self._queue.get(timeout=0.005)
            except Empty:
                action = payload = None

            if action is not None:
                with self._lock:
                    enabled = self._enabled
                if enabled and not self._stop_event.is_set():
                    self._dispatch_action(action, payload)

            with self._lock:
                enabled = self._enabled
                move = self._latest_move

            now = self._clock()
            if (
                enabled
                and move is not None
                and move != last_move
                and now - last_move_time >= self._move_interval
                and not self._stop_event.is_set()
            ):
                self._dispatch_action("move", move)
                last_move = move
                last_move_time = now
            elif move is None:
                last_move = None

    def _dispatch_action(self, action, payload):
        try:
            if action == "move":
                result = self.desktop.move_pointer_normalized(*payload)
            elif action == "click":
                result = self.desktop.click_pointer_normalized(*payload)
            elif action == "confirm":
                result = self.desktop.execute("confirm")
            else:
                return

            if getattr(result, "success", True):
                self.last_action = getattr(result, "message", None) or action
                self.last_error = None
            else:
                self.last_error = getattr(result, "message", None) or (
                    f"Desktop action failed: {action}"
                )
        except Exception as error:
            self.last_error = f"{type(error).__name__}: {error}"
