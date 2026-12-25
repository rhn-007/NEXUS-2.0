"""Smoothing for hand position and palm rotation."""
from __future__ import annotations

import math


class OneEuroFilter:
    """Heavy smoothing when a signal is still, light smoothing when it moves."""

    def __init__(self, min_cutoff: float, beta: float):
        self.min_cutoff, self.beta = float(min_cutoff), float(beta)
        self.reset()

    def reset(self):
        self._value = None
        self._speed = 0.0

    @staticmethod
    def _alpha(cutoff, dt):
        return 1.0 / (1.0 + 1.0 / (2 * math.pi * cutoff * dt))

    def __call__(self, value: float, dt: float) -> float:
        if self._value is None:
            self._value = value
            return value
        dt = min(0.2, max(0.005, dt))
        speed = (value - self._value) / dt
        self._speed += self._alpha(1.0, dt) * (speed - self._speed)
        cutoff = self.min_cutoff + self.beta * abs(self._speed)
        self._value += self._alpha(cutoff, dt) * (value - self._value)
        return self._value


def shortest_angle(a: float, b: float) -> float:
    """Signed smallest rotation from b to a, in radians."""
    return math.atan2(math.sin(a - b), math.cos(a - b))


class RotationTracker:
    """Turn noisy palm angles into a stable offset from the angle at grab time.

    The result is always measured from the baseline, so noise cannot
    accumulate. A sudden jump is ignored; if it persists it is absorbed
    without moving the object.
    """

    def __init__(self, *, smoothing: float, deadzone: float, outlier: float = 0.6):
        self.deadzone, self.outlier = float(deadzone), float(outlier)
        # smoothing 0..1 -> cutoff 8 Hz .. 0.5 Hz
        self._filter = OneEuroFilter(8.0 - 7.5 * smoothing, 0.6)
        self._last = None
        self._total = 0.0
        self._rejected = 0
        self._engaged = 0.0  # +1 / -1 once the dead zone has been left
        self._output = 0.0

    def update(self, angle: float | None, dt: float) -> float:
        if angle is None:
            return self._output
        if self._last is None:
            self._last = angle
            self._filter(0.0, dt)
            return 0.0
        step = shortest_angle(angle, self._last)
        if abs(step) > self.outlier:
            self._rejected += 1
            if self._rejected >= 3:
                self._last, self._rejected = angle, 0
            return self._output
        self._rejected, self._last = 0, angle
        self._total += step
        value = self._filter(self._total, dt)
        if not self._engaged and abs(value) > self.deadzone:
            self._engaged = math.copysign(1.0, value)
        if self._engaged:
            self._output = value - self._engaged * self.deadzone
        return self._output
