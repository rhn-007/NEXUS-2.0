"""Pure hand-pose recognition; deliberately does not execute any actions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
import math

from .landmarks import HandLandmarks, Point3D


class Gesture(str, Enum):
    OPEN_PALM = "open_palm"
    FIST = "fist"
    POINT = "point"
    TWO_FINGER_CURSOR = "two_finger_cursor"
    PEACE = "peace"
    PINCH = "pinch"
    THUMBS_UP = "thumbs_up"
    THUMBS_DOWN = "thumbs_down"
    THREE_FINGERS = "three_fingers"
    FOUR_FINGERS = "four_fingers"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class GestureDetection:
    gesture: Gesture
    handedness: str
    confidence: float
    details: dict[str, bool]

    def __post_init__(self):
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))

    @property
    def recognized(self) -> bool:
        return self.gesture is not Gesture.UNKNOWN


class GestureRecognizer:
    """Classify a single hand pose without triggering desktop operations."""

    def __init__(
        self,
        finger_angle_threshold: float = 150.0,
        pinch_ratio_threshold: float = 0.36,
        pinch_release_ratio_threshold: float = 0.50,
        minimum_handedness_confidence: float = 0.0,
        thumb_direction_deadzone: float = 0.035,
        cursor_gap_enter: float = 0.42,
        cursor_gap_exit: float = 0.52,
        thumb_index_clearance: float = 0.5,
        thumb_pinky_clearance: float = 1.15,
        pinch_min_reach: float = 1.08,
        max_offframe_points: int = 3,
        aspect_ratio: float = 1.0,
    ):
        if not 90.0 <= finger_angle_threshold <= 180.0:
            raise ValueError("finger_angle_threshold must be 90..180.")
        if not 0.05 <= pinch_ratio_threshold <= 1.0:
            raise ValueError("pinch_ratio_threshold must be 0.05..1.0.")
        if not pinch_ratio_threshold <= pinch_release_ratio_threshold <= 1.0:
            raise ValueError(
                "pinch_release_ratio_threshold must be >= pinch_ratio_threshold and <= 1.0."
            )
        if not 0.0 <= minimum_handedness_confidence <= 1.0:
            raise ValueError("minimum_handedness_confidence must be 0..1.")
        if not 0.0 <= thumb_direction_deadzone <= 0.25:
            raise ValueError("thumb_direction_deadzone must be 0..0.25.")
        self.finger_angle_threshold = finger_angle_threshold
        self.pinch_ratio_threshold = pinch_ratio_threshold
        self.pinch_release_ratio_threshold = pinch_release_ratio_threshold
        self.minimum_handedness_confidence = minimum_handedness_confidence
        self.thumb_direction_deadzone = float(thumb_direction_deadzone)
        if not 0.0 < cursor_gap_enter <= cursor_gap_exit:
            raise ValueError("cursor gaps must satisfy 0 < enter <= exit.")
        self.cursor_gap_enter = float(cursor_gap_enter)
        self.cursor_gap_exit = float(cursor_gap_exit)
        self.thumb_index_clearance = float(thumb_index_clearance)
        self.thumb_pinky_clearance = float(thumb_pinky_clearance)
        self.pinch_min_reach = float(pinch_min_reach)
        self.max_offframe_points = int(max_offframe_points)
        self.aspect_ratio = float(aspect_ratio)
        self._pinch_active: dict[str, bool] = {}
        self._cursor_active: dict[str, bool] = {}

    def reset(self):
        """Forget all latch state."""
        self._pinch_active.clear()
        self._cursor_active.clear()

    def reset_missing_hands(self, current_handednesses):
        """Forget pinch latch state for hands that disappeared from the frame."""
        current = set(current_handednesses)
        for latch in (self._pinch_active, self._cursor_active):
            for side in list(latch):
                if side not in current:
                    del latch[side]

    @staticmethod
    def _distance_2d(hand: HandLandmarks, first: int, second: int) -> float:
        """Image-plane distance; ignore noisy MediaPipe depth estimates."""
        a, b = hand.points[first], hand.points[second]
        return math.hypot(a.x - b.x, a.y - b.y)

    def _thumb_direction(self, hand: HandLandmarks) -> str:
        """Classify a clearly vertical thumb pose in image coordinates."""
        base = hand.points[2]
        tip = hand.points[4]
        delta_y = tip.y - base.y
        if delta_y <= -self.thumb_direction_deadzone:
            return "up"
        if delta_y >= self.thumb_direction_deadzone:
            return "down"
        return "sideways"

    def recognize(self, hand: HandLandmarks) -> GestureDetection:
        """Return a pose label and heuristic confidence (never an action)."""
        if not isinstance(hand, HandLandmarks):
            raise TypeError("hand must be a HandLandmarks instance.")

        handedness = hand.handedness
        if hand.handedness_score < self.minimum_handedness_confidence:
            handedness = "Unknown"

        offframe = sum(
            not (-0.02 <= point.x <= 1.02 and -0.02 <= point.y <= 1.02)
            for point in hand.points
        )
        if self.aspect_ratio != 1.0:
            hand = HandLandmarks(
                tuple(
                    Point3D(p.x * self.aspect_ratio, p.y, p.z * self.aspect_ratio)
                    for p in hand.points
                ),
                hand.handedness,
                hand.handedness_score,
            )
        if offframe > self.max_offframe_points or hand.palm_width < 1e-3:
            self._pinch_active[handedness] = False
            self._cursor_active[handedness] = False
            return GestureDetection(Gesture.UNKNOWN, handedness, 0.0, {})

        states = {
            finger: hand.finger_extension(finger, self.finger_angle_threshold)
            for finger in ("thumb", "index", "middle", "ring", "pinky")
        }
        thumb, index, middle, ring, pinky = (
            states["thumb"], states["index"], states["middle"],
            states["ring"], states["pinky"],
        )

        palm_width = max(hand.palm_width, 1e-6)
        thumb = states["thumb"] = bool(
            thumb
            and hand.distance(4, 5) / palm_width >= self.thumb_index_clearance
            and hand.distance(4, 17) / palm_width >= self.thumb_pinky_clearance
        )

        # Pinch is evaluated before the two-finger cursor pose. In real camera
        # frames the middle finger can remain extended during a pinch, and the
        # old priority order incorrectly labelled that pose as cursor/peace.
        # Use image-plane distances so noisy landmark depth does not break it.
        pinch_palm_width = max(self._distance_2d(hand, 5, 17), 1e-6)
        # A three-finger pinch requires the thumb, index, and middle
        # fingertips to converge. Using the larger gap means both fingers
        # must be close to the thumb, not just the index finger.
        pinch_ratio = max(
            self._distance_2d(hand, 4, 8),
            self._distance_2d(hand, 4, 12),
        ) / pinch_palm_width
        was_pinching = self._pinch_active.get(handedness, False)
        threshold = (
            self.pinch_release_ratio_threshold
            if was_pinching else self.pinch_ratio_threshold
        )
        # Reject a closed fist: its index tip folds back toward the wrist.
        # A permissive reach margin rejects fully folded fists without rejecting
        # the naturally bent index finger used in many real pinch poses.
        reaching = (
            self._distance_2d(hand, 0, 8)
            >= self.pinch_min_reach * self._distance_2d(hand, 0, 5)
        )
        if pinch_ratio <= threshold and reaching:
            self._pinch_active[handedness] = True
            self._cursor_active[handedness] = False
            gesture = Gesture.PINCH
            confidence = min(1.0, max(0.0, 1.0 - pinch_ratio / threshold))
        elif index and middle and not ring and not pinky:
            self._pinch_active[handedness] = False
            fingertip_gap = hand.distance(8, 12) / palm_width
            limit = (
                self.cursor_gap_exit
                if self._cursor_active.get(handedness, False)
                else self.cursor_gap_enter
            )
            self._cursor_active[handedness] = fingertip_gap <= limit
            if fingertip_gap <= limit:
                gesture, confidence = Gesture.TWO_FINGER_CURSOR, 0.9
            else:
                gesture, confidence = Gesture.PEACE, 0.85
        else:
            self._pinch_active[handedness] = False
            self._cursor_active[handedness] = False
            if thumb and not index and not middle and not ring and not pinky:
                direction = self._thumb_direction(hand)
                if direction == "up":
                    gesture, confidence = Gesture.THUMBS_UP, 0.85
                elif direction == "down":
                    gesture, confidence = Gesture.THUMBS_DOWN, 0.85
                else:
                    gesture, confidence = Gesture.UNKNOWN, 0.0
            elif not thumb and index and middle and ring and not pinky:
                gesture, confidence = Gesture.THREE_FINGERS, 0.85
            elif not thumb and index and middle and ring and pinky:
                gesture, confidence = Gesture.FOUR_FINGERS, 0.85
            elif index and not middle and not ring and not pinky and not thumb:
                gesture, confidence = Gesture.POINT, 0.85
            elif thumb and index and middle and ring and pinky:
                gesture, confidence = Gesture.OPEN_PALM, 0.9
            elif not index and not middle and not ring and not pinky:
                gesture, confidence = Gesture.FIST, 0.8
            else:
                gesture, confidence = Gesture.UNKNOWN, 0.0

        return GestureDetection(
            gesture=gesture,
            handedness=handedness,
            confidence=confidence,
            details=states,
        )
