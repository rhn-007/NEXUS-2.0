"""Detection-only two-hand motion and pose events for NEXUS.

Events are descriptive signals only. This module never performs desktop
operations or changes the existing hand-control activation state.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
import time

from .gesture_recognizer import Gesture
from .runtime import hand_size, palm_center


@dataclass
class _PairState:
    # (time, smoothed separation, smoothed separation / hand size)
    samples: deque = field(default_factory=deque)
    last_seen: float | None = None
    last_motion_at: float = float("-inf")
    armed: bool = True
    separation: float | None = None
    size: float | None = None
    open_since: float | None = None
    open_anchor: float = 0.0
    open_emitted: bool = False


class TwoHandRecognizer:
    """Recognize zoom-like motions and open-palm holds with two open hands.

    Separation is the 2-D distance between palm centres, so it does not matter
    which hand is on which side of the image. A zoom needs both the distance
    and the distance relative to hand size to change; moving both hands towards
    or away from the camera changes only the former and is ignored.
    """

    def __init__(
        self,
        *,
        min_separation_change: float = 0.12,
        min_relative_change: float = 0.15,
        min_duration: float = 0.12,
        max_duration: float = 0.85,
        motion_cooldown: float = 0.8,
        open_hold_seconds: float = 0.5,
        smoothing: float = 0.7,
        rest_window: float = 0.2,
        rest_change: float = 0.03,
        still_tolerance: float = 0.05,
        max_sample_gap: float = 0.6,
        reference_hand_size: float = 0.18,
        aspect_ratio: float = 1.0,
    ):
        if min_separation_change <= 0 or min_relative_change < 0:
            raise ValueError("change thresholds must be positive.")
        if min_duration < 0 or max_duration <= min_duration:
            raise ValueError("duration bounds must satisfy 0 <= min < max.")
        if motion_cooldown < 0 or open_hold_seconds < 0:
            raise ValueError("cooldowns and hold durations cannot be negative.")
        if not 0 < smoothing <= 1 or max_sample_gap <= 0 or reference_hand_size <= 0:
            raise ValueError("invalid smoothing, gap or reference size.")
        self.min_separation_change = float(min_separation_change)
        self.min_relative_change = float(min_relative_change)
        self.min_duration = float(min_duration)
        self.max_duration = float(max_duration)
        self.motion_cooldown = float(motion_cooldown)
        self.open_hold_seconds = float(open_hold_seconds)
        self.smoothing = float(smoothing)
        self.rest_window = float(rest_window)
        self.rest_change = float(rest_change)
        self.still_tolerance = float(still_tolerance)
        self.max_sample_gap = float(max_sample_gap)
        self.reference_hand_size = float(reference_hand_size)
        self.aspect_ratio = float(aspect_ratio)
        self._state = _PairState()

    def reset(self) -> None:
        self._state = _PairState()

    def _distance(self, first, second) -> float:
        (ax, ay), (bx, by) = palm_center(first), palm_center(second)
        return math.hypot((ax - bx) * self.aspect_ratio, ay - by)

    def _smooth(self, previous, value):
        if previous is None:
            return value
        return previous + self.smoothing * (value - previous)

    def update(self, hands, detections, *, now: float | None = None) -> tuple[str, ...]:
        """Return event names for the current frame; never dispatch actions."""
        timestamp = time.monotonic() if now is None else float(now)
        by_side = {hand.handedness: hand for hand in hands
                   if hand.handedness in {"Left", "Right"}}
        gestures = {item.handedness: item.gesture for item in detections}
        if (
            set(by_side) != {"Left", "Right"}
            or gestures.get("Left") is not Gesture.OPEN_PALM
            or gestures.get("Right") is not Gesture.OPEN_PALM
        ):
            self.reset()
            return ()

        state = self._state
        if state.last_seen is not None and not (
            0 <= timestamp - state.last_seen <= self.max_sample_gap
        ):
            self.reset()
            state = self._state
        state.last_seen = timestamp

        left, right = by_side["Left"], by_side["Right"]
        state.separation = self._smooth(state.separation, self._distance(left, right))
        size = (hand_size(left, self.aspect_ratio) + hand_size(right, self.aspect_ratio)) / 2
        state.size = max(self._smooth(state.size, size), 1e-6)
        separation = state.separation
        ratio = separation / state.size
        events = []

        if (
            state.open_since is None
            or abs(separation - state.open_anchor) > self.still_tolerance
        ):
            state.open_since, state.open_anchor = timestamp, separation
        elif (
            not state.open_emitted
            and timestamp - state.open_since >= self.open_hold_seconds
        ):
            events.append("two_hands_open")
            state.open_emitted = True

        samples = state.samples
        samples.append((timestamp, separation, ratio))
        while timestamp - samples[0][0] > self.max_duration:
            samples.popleft()

        if not state.armed:
            recent = [s[1] for s in samples if timestamp - s[0] <= self.rest_window + 0.05]
            if (
                timestamp - state.last_motion_at >= self.motion_cooldown
                and timestamp - samples[0][0] >= self.rest_window
                and len(recent) > 1
                and max(recent) - min(recent) <= self.rest_change
            ):
                state.armed = True
                samples.clear()
                samples.append((timestamp, separation, ratio))
            return tuple(events)

        # Hands nearer the camera look bigger and move further on screen.
        scale = min(1.6, max(0.6, state.size / self.reference_hand_size))
        for start_time, start_separation, start_ratio in samples:
            if timestamp - start_time < self.min_duration:
                break
            change = separation - start_separation
            relative = (ratio - start_ratio) / max(start_ratio, 1e-6)
            if (
                abs(change) >= self.min_separation_change * scale
                and abs(relative) >= self.min_relative_change
                and change * relative > 0
            ):
                events.append("zoom_in" if change > 0 else "zoom_out")
                state.last_motion_at = timestamp
                state.armed = False
                samples.clear()
                samples.append((timestamp, separation, ratio))
                break
        return tuple(events)
