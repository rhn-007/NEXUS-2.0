"""Calibrated hand-to-screen coordinate mapping for NEXUS."""

from __future__ import annotations


class CursorMapper:
    """Map a comfortable camera-space rectangle onto the full desktop.

    Bounds are normalized camera coordinates captured during calibration. Values
    outside the calibrated rectangle are clamped, so reaching its edges reaches
    the screen edges without requiring the hand to reach the camera frame edges.
    """

    def __init__(
        self, *, left: float = 0.10, right: float = 0.90,
        top: float = 0.10, bottom: float = 0.90,
    ):
        self.set_bounds(left=left, right=right, top=top, bottom=bottom)

    def set_bounds(self, *, left: float, right: float, top: float, bottom: float):
        values = (left, right, top, bottom)
        if any(not isinstance(value, (int, float)) for value in values):
            raise TypeError("Calibration bounds must be numeric.")
        if not (0.0 <= left < right <= 1.0):
            raise ValueError("Horizontal calibration must satisfy 0 <= left < right <= 1.")
        if not (0.0 <= top < bottom <= 1.0):
            raise ValueError("Vertical calibration must satisfy 0 <= top < bottom <= 1.")
        if right - left < 0.15 or bottom - top < 0.15:
            raise ValueError("The calibrated region is too small; spread the bounds further apart.")
        self.left, self.right = float(left), float(right)
        self.top, self.bottom = float(top), float(bottom)

    def map(self, x: float, y: float) -> tuple[float, float]:
        """Clamp camera coordinates to the calibrated region and remap 0..1."""
        x, y = float(x), float(y)
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError("Pointer coordinates must be normalized to 0..1.")
        mapped_x = (min(self.right, max(self.left, x)) - self.left) / (self.right - self.left)
        mapped_y = (min(self.bottom, max(self.top, y)) - self.top) / (self.bottom - self.top)
        return mapped_x, mapped_y

    @property
    def bounds(self) -> dict[str, float]:
        return {
            "left": self.left, "right": self.right,
            "top": self.top, "bottom": self.bottom,
        }
