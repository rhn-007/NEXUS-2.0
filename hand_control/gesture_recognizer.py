"""Pure hand-pose recognition; deliberately does not execute any actions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .landmarks import HandLandmarks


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

    @property
    def recognized(self) -> bool:
        return self.gesture is not Gesture.UNKNOWN


class GestureRecognizer:
    """Classify a single hand pose without triggering desktop operations."""

    def __init__(
        self,
        finger_angle_threshold: float = 150.0,
        pinch_ratio_threshold: float = 0.28,
        pinch_release_ratio_threshold: float = 0.42,
        minimum_handedness_confidence: float = 0.0,
        thumb_direction_deadzone: float = 0.035,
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
        self._pinch_active: dict[str, bool] = {}

    def reset_missing_hands(self, current_handednesses):
        """Forget pinch latch state for hands that disappeared from the frame."""
        current = set(current_handednesses)
        for side in list(self._pinch_active):
            if side not in current:
                del self._pinch_active[side]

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

        states = {
            finger: hand.finger_extension(finger, self.finger_angle_threshold)
            for finger in ("thumb", "index", "middle", "ring", "pinky")
        }
        thumb, index, middle, ring, pinky = (
            states["thumb"], states["index"], states["middle"],
            states["ring"], states["pinky"],
        )

        palm_width = max(hand.palm_width, 1e-6)
        pinch_ratio = hand.distance(4, 8) / palm_width

        # Keep the existing two-finger cursor / peace distinction ahead of
        # pinch so a moving cursor cannot accidentally become a click.
        if index and middle and not ring and not pinky:
            self._pinch_active[handedness] = False
            fingertip_gap = hand.distance(8, 12) / palm_width
            if fingertip_gap <= 0.46:
                gesture, confidence = Gesture.TWO_FINGER_CURSOR, 0.9
            else:
                gesture, confidence = Gesture.PEACE, 0.85
        else:
            was_pinching = self._pinch_active.get(handedness, False)
            threshold = (
                self.pinch_release_ratio_threshold
                if was_pinching else self.pinch_ratio_threshold
            )
            if pinch_ratio <= threshold:
                self._pinch_active[handedness] = True
                gesture = Gesture.PINCH
                confidence = min(1.0, max(0.0, 1.0 - pinch_ratio / threshold))
            else:
                self._pinch_active[handedness] = False
                extended_count = sum((index, middle, ring, pinky))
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
