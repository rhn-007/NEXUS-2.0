"""Temporal swipe recognition from normalized hand landmarks.

This module only detects motion. It deliberately performs no desktop actions.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import time

from .landmarks import HandLandmarks


class SwipeDirection(str, Enum):
    LEFT = "swipe_left"
    RIGHT = "swipe_right"
    UP = "swipe_up"
    DOWN = "swipe_down"


@dataclass
class _MotionState:
    samples: deque = field(default_factory=deque)
    last_event_at: float = float("-inf")


class SwipeRecognizer:
    """Recognize deliberate cardinal swipes independently for each hand."""

    def __init__(
        self,
        *,
        min_displacement: float = 0.18,
        min_duration: float = 0.08,
        max_duration: float = 0.70,
        dominance_ratio: float = 1.5,
        cooldown: float = 0.45,
    ):
        if min_displacement <= 0:
            raise ValueError("min_displacement must be positive.")
        if min_duration < 0 or max_duration <= min_duration:
            raise ValueError("duration bounds must satisfy 0 <= min < max.")
        if dominance_ratio <= 1:
            raise ValueError("dominance_ratio must be greater than 1.")
        if cooldown < 0:
            raise ValueError("cooldown cannot be negative.")
        self.min_displacement = float(min_displacement)
        self.min_duration = float(min_duration)
        self.max_duration = float(max_duration)
        self.dominance_ratio = float(dominance_ratio)
        self.cooldown = float(cooldown)
        self._states: dict[str, _MotionState] = {}

    @staticmethod
    def _center(hand: HandLandmarks) -> tuple[float, float]:
        points = [hand.points[index] for index in (0, 5, 9, 13, 17)]
        return (
            sum(point.x for point in points) / len(points),
            sum(point.y for point in points) / len(points),
        )

    def reset(self) -> None:
        self._states.clear()

    def reset_missing_hands(self, current_handednesses) -> None:
        current = set(current_handednesses)
        for side in list(self._states):
            if side not in current:
                del self._states[side]

    def update(self, hand: HandLandmarks, *, now: float | None = None) -> SwipeDirection | None:
        if not isinstance(hand, HandLandmarks):
            raise TypeError("hand must be a HandLandmarks instance.")
        side = hand.handedness
        if side not in {"Left", "Right"}:
            return None
        timestamp = time.monotonic() if now is None else float(now)
        x, y = self._center(hand)
        state = self._states.setdefault(side, _MotionState())

        if timestamp < state.last_event_at:
            state.samples.clear()
        if timestamp - state.last_event_at < self.cooldown:
            state.samples.clear()
            state.samples.append((timestamp, x, y))
            return None

        state.samples.append((timestamp, x, y))
        while len(state.samples) > 2 and timestamp - state.samples[1][0] > self.max_duration:
            state.samples.popleft()

        if len(state.samples) < 2:
            return None

        start_time, start_x, start_y = state.samples[0]
        duration = timestamp - start_time
        if duration > self.max_duration:
            state.samples.clear()
            state.samples.append((timestamp, x, y))
            return None
        if duration < self.min_duration:
            return None

        dx, dy = x - start_x, y - start_y
        abs_x, abs_y = abs(dx), abs(dy)
        if max(abs_x, abs_y) < self.min_displacement:
            return None

        if abs_x >= abs_y * self.dominance_ratio:
            direction = SwipeDirection.RIGHT if dx > 0 else SwipeDirection.LEFT
        elif abs_y >= abs_x * self.dominance_ratio:
            direction = SwipeDirection.DOWN if dy > 0 else SwipeDirection.UP
        else:
            return None

        state.last_event_at = timestamp
        state.samples.clear()
        state.samples.append((timestamp, x, y))
        return direction
