"""Geometry helpers for MediaPipe's 21-point hand landmark output.

This module has no camera or desktop-control side effects. Coordinates are
normalized to the input image, as provided by MediaPipe.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Sequence


LANDMARK_COUNT = 21


@dataclass(frozen=True)
class Point3D:
    x: float
    y: float
    z: float


@dataclass(frozen=True)
class HandLandmarks:
    """Validated, immutable view of one MediaPipe hand."""

    points: tuple[Point3D, ...]
    handedness: str = "Unknown"
    handedness_score: float = 0.0

    def __post_init__(self):
        if len(self.points) != LANDMARK_COUNT:
            raise ValueError(f"Expected {LANDMARK_COUNT} landmarks.")
        if self.handedness not in {"Left", "Right", "Unknown"}:
            raise ValueError("handedness must be Left, Right, or Unknown.")
        if not 0.0 <= self.handedness_score <= 1.0:
            raise ValueError("handedness_score must be between 0 and 1.")

    @classmethod
    def from_mediapipe(cls, landmarks, handedness="Unknown", score=0.0):
        """Convert MediaPipe NormalizedLandmark objects into plain values."""
        points = tuple(
            Point3D(float(point.x), float(point.y), float(point.z))
            for point in landmarks
        )
        return cls(points, handedness, float(score))

    def distance(self, first: int, second: int) -> float:
        """Return normalized 3-D distance between two landmark indices."""
        a, b = self.points[first], self.points[second]
        return math.sqrt(
            (a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2
        )

    def joint_angle(self, first: int, joint: int, last: int) -> float:
        """Return the angle at joint in degrees (0 to 180)."""
        a, b, c = self.points[first], self.points[joint], self.points[last]
        ba = (a.x - b.x, a.y - b.y, a.z - b.z)
        bc = (c.x - b.x, c.y - b.y, c.z - b.z)
        lengths = math.sqrt(sum(v * v for v in ba)) * math.sqrt(
            sum(v * v for v in bc)
        )
        if lengths <= 1e-12:
            return 0.0
        dot = sum(x * y for x, y in zip(ba, bc))
        cosine = max(-1.0, min(1.0, dot / lengths))
        return math.degrees(math.acos(cosine))

    def finger_extension(self, finger: str, angle_threshold: float = 150.0):
        """Estimate whether a finger is extended using its middle joint.

        This angle-based test is less dependent on image orientation than
        comparing fingertip and joint y-coordinates.
        """
        joints = {
            "index": (5, 6, 7),
            "middle": (9, 10, 11),
            "ring": (13, 14, 15),
            "pinky": (17, 18, 19),
            "thumb": (2, 3, 4),
        }
        if finger not in joints:
            raise ValueError(f"Unknown finger: {finger}")
        first, joint, last = joints[finger]
        angle = self.joint_angle(first, joint, last)
        tip = 8 if finger == "index" else 12 if finger == "middle" else (
            16 if finger == "ring" else 20 if finger == "pinky" else 4
        )
        wrist_distance = self.distance(0, tip)
        base_distance = self.distance(0, first)
        return angle >= angle_threshold and wrist_distance > base_distance

    def finger_states(self) -> dict[str, bool]:
        """Return extension estimates for all five fingers."""
        return {
            finger: self.finger_extension(finger)
            for finger in ("thumb", "index", "middle", "ring", "pinky")
        }

    @property
    def palm_width(self) -> float:
        """Distance between index and pinky MCP joints."""
        return self.distance(5, 17)
