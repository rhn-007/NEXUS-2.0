"""Explicit, fail-closed hand-control activation state machine.

A right-hand peace sign held for five seconds activates the mode. Once active,
a right-hand fist held for five seconds deactivates it. Losing the right hand
for five seconds also deactivates it. This module never performs desktop,
keyboard, or mouse operations.
"""

from __future__ import annotations

from dataclasses import dataclass
import time

from .gesture_recognizer import Gesture, GestureDetection


@dataclass(frozen=True)
class ActivationStatus:
    active: bool
    prompt: str
    hold_progress: float
    event: str | None = None


class GestureActivation:
    """Manage deliberate activation/deactivation from stabilized detections."""

    def __init__(
        self,
        hold_seconds: float = 5.0,
        tracking_timeout: float = 5.0,
        cooldown_seconds: float = 1.0,
        max_frame_gap: float | None = None,
    ):
        if hold_seconds <= 0:
            raise ValueError("hold_seconds must be positive.")
        if tracking_timeout <= 0:
            raise ValueError("tracking_timeout must be positive.")
        if cooldown_seconds < 0:
            raise ValueError("cooldown_seconds cannot be negative.")

        if max_frame_gap is not None and max_frame_gap <= 0:
            raise ValueError("max_frame_gap must be positive.")

        self.max_frame_gap = max_frame_gap
        self._last_update: float | None = None
        self.hold_seconds = float(hold_seconds)
        self.tracking_timeout = float(tracking_timeout)
        self.cooldown_seconds = float(cooldown_seconds)
        self.active = False
        self._hold_gesture: Gesture | None = None
        self._hold_started: float | None = None
        self._last_right_hand_seen: float | None = None
        self._tracking_lost_since: float | None = None
        self._last_transition: float | None = None

    def reset(self):
        """Return to disabled state and clear all timing state."""
        self.active = False
        self._hold_gesture = None
        self._hold_started = None
        self._last_right_hand_seen = None
        self._tracking_lost_since = None
        self._last_transition = None
        self._last_update = None

    def update(
        self,
        detections: list[GestureDetection],
        now: float | None = None,
    ) -> ActivationStatus:
        """Consume one frame of stabilized detections and return UI status."""
        now = time.monotonic() if now is None else float(now)
        right_hand = next(
            (item for item in detections if item.handedness == "Right"),
            None,
        )

        event = None
        # Frames that never arrived cannot count towards a hold.
        if (
            self.max_frame_gap is not None
            and self._last_update is not None
            and now - self._last_update > self.max_frame_gap
        ):
            self._clear_hold()
        self._last_update = now
        # The timeout also applies if the hand returns after a stall.
        if (
            self.active
            and self._tracking_lost_since is not None
            and now - self._tracking_lost_since >= self.tracking_timeout
        ):
            self.active = False
            self._last_transition = now
            self._tracking_lost_since = None
            self._clear_hold()
            event = "tracking_lost"

        if right_hand is None:
            self._clear_hold()
            if self.active:
                if self._tracking_lost_since is None:
                    self._tracking_lost_since = now
                elif now - self._tracking_lost_since >= self.tracking_timeout:
                    self.active = False
                    self._last_transition = now
                    self._last_right_hand_seen = None
                    self._tracking_lost_since = None
                    event = "tracking_lost"
        else:
            self._last_right_hand_seen = now
            self._tracking_lost_since = None

        if right_hand is not None and event is None:
            if (
                self._last_transition is not None
                and now - self._last_transition < self.cooldown_seconds
            ):
                self._clear_hold()
            else:
                target = Gesture.FIST if self.active else Gesture.PEACE
                if right_hand.gesture is target:
                    if self._hold_gesture is not target:
                        self._hold_gesture = target
                        self._hold_started = now
                    elapsed = now - self._hold_started
                    if elapsed >= self.hold_seconds:
                        self.active = not self.active
                        self._last_transition = now
                        self._clear_hold()
                        event = "deactivated" if not self.active else "activated"
                else:
                    self._clear_hold()

        progress = 0.0
        if self._hold_started is not None:
            progress = min(
                1.0, max(0.0, (now - self._hold_started) / self.hold_seconds)
            )

        if self.active:
            prompt = "HAND CONTROL ACTIVE - hold FIST 5s to deactivate"
        else:
            prompt = "HAND CONTROL DISABLED - hold PEACE 5s to activate"

        return ActivationStatus(self.active, prompt, progress, event)

    def _clear_hold(self):
        self._hold_gesture = None
        self._hold_started = None
