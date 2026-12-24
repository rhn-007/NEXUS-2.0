"""Temporal swipe recognition from normalized hand landmarks.

This module only detects motion. It deliberately performs no desktop actions.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import math
import time

from .landmarks import HandLandmarks
from .runtime import palm_center


class SwipeDirection(str, Enum):
    LEFT = "swipe_left"
    RIGHT = "swipe_right"
    UP = "swipe_up"
    DOWN = "swipe_down"


@dataclass
class _MotionState:
    first_seen: float
    samples: deque = field(default_factory=deque)
    last_event_at: float = float("-inf")
    armed: bool = True


class SwipeRecognizer:
    """Recognize deliberate cardinal swipes independently for each hand.

    After a swipe the hand must come to rest before another one counts, so a
    long movement or the return stroke does not produce extra events.
    Directions are as seen in the (possibly mirrored) camera image.
    """

    def __init__(
        self,
        *,
        min_displacement: float = 0.18,
        min_duration: float = 0.08,
        max_duration: float = 0.70,
        dominance_ratio: float = 1.5,
        cooldown: float = 0.45,
        max_sample_gap: float = 0.25,
        min_straightness: float = 0.8,
        rest_window: float = 0.15,
        rest_distance: float = 0.035,
        settle_seconds: float = 0.0,
        aspect_ratio: float = 1.0,
    ):
        if min_displacement <= 0:
            raise ValueError("min_displacement must be positive.")
        if min_duration < 0 or max_duration <= min_duration:
            raise ValueError("duration bounds must satisfy 0 <= min < max.")
        if dominance_ratio <= 1:
            raise ValueError("dominance_ratio must be greater than 1.")
        if cooldown < 0:
            raise ValueError("cooldown cannot be negative.")
        if max_sample_gap <= 0 or not 0 < min_straightness <= 1:
            raise ValueError("invalid gap or straightness setting.")
        self.min_displacement = float(min_displacement)
        self.min_duration = float(min_duration)
        self.max_duration = float(max_duration)
        self.dominance_ratio = float(dominance_ratio)
        self.cooldown = float(cooldown)
        self.max_sample_gap = float(max_sample_gap)
        self.min_straightness = float(min_straightness)
        self.rest_window = float(rest_window)
        self.rest_distance = float(rest_distance)
        self.settle_seconds = float(settle_seconds)
        self.aspect_ratio = float(aspect_ratio)
        self._states: dict[str, _MotionState] = {}

    def reset(self) -> None:
        self._states.clear()

    def reset_hand(self, side: str) -> None:
        self._states.pop(side, None)

    def reset_missing_hands(self, current_handednesses) -> None:
        current = set(current_handednesses)
        for side in list(self._states):
            if side not in current:
                del self._states[side]

    def _at_rest(self, samples) -> bool:
        now = samples[-1][0]
        if now - samples[0][0] < self.rest_window:
            return False
        recent = [s for s in samples if now - s[0] <= self.rest_window + 0.05]
        _, x, y = recent[-1]
        return len(recent) > 1 and all(
            math.hypot(x - sx, y - sy) <= self.rest_distance for _, sx, sy in recent
        )

    def update(self, hand: HandLandmarks, *, now: float | None = None) -> SwipeDirection | None:
        if not isinstance(hand, HandLandmarks):
            raise TypeError("hand must be a HandLandmarks instance.")
        side = hand.handedness
        if side not in {"Left", "Right"}:
            return None
        timestamp = time.monotonic() if now is None else float(now)
        x, y = palm_center(hand)
        x *= self.aspect_ratio
        state = self._states.get(side)
        if state is None:
            state = self._states[side] = _MotionState(first_seen=timestamp)
        if timestamp - state.first_seen < self.settle_seconds:
            return None

        samples = state.samples
        if samples and not 0 <= timestamp - samples[-1][0] <= self.max_sample_gap:
            samples.clear()  # interrupted trajectory
        samples.append((timestamp, x, y))
        while timestamp - samples[0][0] > self.max_duration:
            samples.popleft()

        if not state.armed:
            if timestamp - state.last_event_at < self.cooldown or not self._at_rest(samples):
                return None
            state.armed = True
            samples.clear()
            samples.append((timestamp, x, y))
            return None

        # Search every start point so that a pause before the swipe does not
        # dilute it. Path length is accumulated backwards from the newest.
        path = 0.0
        later = samples[-1]
        for sample in reversed(samples):
            start_time, start_x, start_y = sample
            path += math.hypot(later[1] - start_x, later[2] - start_y)
            later = sample
            if timestamp - start_time < self.min_duration:
                continue
            dx, dy = x - start_x, y - start_y
            abs_x, abs_y = abs(dx), abs(dy)
            if max(abs_x, abs_y) < self.min_displacement:
                continue
            if math.hypot(dx, dy) < self.min_straightness * path:
                continue
            if abs_x >= abs_y * self.dominance_ratio:
                direction = SwipeDirection.RIGHT if dx > 0 else SwipeDirection.LEFT
            elif abs_y >= abs_x * self.dominance_ratio:
                direction = SwipeDirection.DOWN if dy > 0 else SwipeDirection.UP
            else:
                continue
            state.last_event_at = timestamp
            state.armed = False
            samples.clear()
            samples.append((timestamp, x, y))
            return direction
        return None
