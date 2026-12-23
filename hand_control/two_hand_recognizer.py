"""Detection-only two-hand motion and pose events for NEXUS.

Events are descriptive signals only. This module never performs desktop
operations or changes the existing hand-control activation state.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import time

from .gesture_recognizer import Gesture
from .landmarks import HandLandmarks


@dataclass
class _PairState:
    samples: deque = field(default_factory=deque)
    last_motion_at: float = float("-inf")
    open_since: float | None = None
    open_emitted: bool = False


class TwoHandRecognizer:
    """Recognize deliberate two-hand zoom-like motions and open-palm holds."""

    def __init__(
        self,
        *,
        min_separation_change: float = 0.12,
        min_duration: float = 0.12,
        max_duration: float = 0.85,
        motion_cooldown: float = 0.8,
        open_hold_seconds: float = 0.5,
    ):
        if min_separation_change <= 0:
            raise ValueError("min_separation_change must be positive.")
        if min_duration < 0 or max_duration <= min_duration:
            raise ValueError("duration bounds must satisfy 0 <= min < max.")
        if motion_cooldown < 0 or open_hold_seconds < 0:
            raise ValueError("cooldowns and hold durations cannot be negative.")
        self.min_separation_change = float(min_separation_change)
        self.min_duration = float(min_duration)
        self.max_duration = float(max_duration)
        self.motion_cooldown = float(motion_cooldown)
        self.open_hold_seconds = float(open_hold_seconds)
        self._state = _PairState()

    @staticmethod
    def _center(hand: HandLandmarks) -> tuple[float, float]:
        indices = (0, 5, 9, 13, 17)
        return (
            sum(hand.points[i].x for i in indices) / len(indices),
            sum(hand.points[i].y for i in indices) / len(indices),
        )

    def reset(self) -> None:
        self._state = _PairState()

    def update(self, hands, detections, *, now: float | None = None) -> tuple[str, ...]:
        """Return event names for the current frame; never dispatch actions."""
        timestamp = time.monotonic() if now is None else float(now)
        by_side = {hand.handedness: hand for hand in hands
                   if hand.handedness in {"Left", "Right"}}
        detected = {item.handedness: item.gesture for item in detections
                    if item.handedness in {"Left", "Right"}}
        if set(by_side) != {"Left", "Right"}:
            self.reset()
            return ()

        left = self._center(by_side["Left"])
        right = self._center(by_side["Right"])
        separation = abs(right[0] - left[0])
        state = self._state
        events = []

        both_open = (
            detected.get("Left") is Gesture.OPEN_PALM
            and detected.get("Right") is Gesture.OPEN_PALM
        )
        if both_open:
            if state.open_since is None:
                state.open_since = timestamp
            elif (
                not state.open_emitted
                and timestamp - state.open_since >= self.open_hold_seconds
            ):
                events.append("two_hands_open")
                state.open_emitted = True
        else:
            state.open_since = None
            state.open_emitted = False

        if timestamp - state.last_motion_at < self.motion_cooldown:
            state.samples.clear()
            state.samples.append((timestamp, separation))
            return tuple(events)

        state.samples.append((timestamp, separation))
        while len(state.samples) > 2 and timestamp - state.samples[1][0] > self.max_duration:
            state.samples.popleft()
        if len(state.samples) < 2:
            return tuple(events)

        start_time, start_separation = state.samples[0]
        duration = timestamp - start_time
        if duration > self.max_duration:
            state.samples.clear()
            state.samples.append((timestamp, separation))
            return tuple(events)
        if duration < self.min_duration:
            return tuple(events)

        change = separation - start_separation
        # Require both palms open for zoom-like events to reduce accidental
        # triggers from ordinary two-hand repositioning.
        if both_open and abs(change) >= self.min_separation_change:
            events.append("zoom_in" if change > 0 else "zoom_out")
            state.last_motion_at = timestamp
            state.samples.clear()
            state.samples.append((timestamp, separation))
        return tuple(events)
