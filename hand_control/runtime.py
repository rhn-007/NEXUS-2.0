"""Conversion and temporal stabilization for live hand gestures.

This layer is deliberately side-effect free: it converts MediaPipe results and
stabilizes labels, but never sends keyboard, mouse, or desktop commands.
"""

from __future__ import annotations

from dataclasses import dataclass

from .gesture_recognizer import Gesture, GestureDetection, GestureRecognizer
from .landmarks import HandLandmarks


def hands_from_result(result) -> list[HandLandmarks]:
    """Convert a MediaPipe HandLandmarkerResult into plain hand records."""
    if result is None:
        return []

    landmark_sets = getattr(result, "hand_landmarks", None) or []
    handedness_sets = getattr(result, "handedness", None) or []
    hands = []

    for index, landmarks in enumerate(landmark_sets):
        side = "Unknown"
        score = 0.0
        if index < len(handedness_sets) and handedness_sets[index]:
            category = handedness_sets[index][0]
            side = getattr(category, "category_name", "Unknown")
            if side not in {"Left", "Right"}:
                side = "Unknown"
            score = float(getattr(category, "score", 0.0) or 0.0)

        hands.append(
            HandLandmarks.from_mediapipe(
                landmarks, handedness=side, score=score
            )
        )
    return hands


def recognize_result(result, recognizer: GestureRecognizer | None = None):
    """Return (hand landmarks, gesture detection) pairs for one frame."""
    recognizer = recognizer or GestureRecognizer()
    hands = hands_from_result(result)
    recognizer.reset_missing_hands(hand.handedness for hand in hands)
    return [(hand, recognizer.recognize(hand)) for hand in hands]


@dataclass
class _HandState:
    candidate: Gesture = Gesture.UNKNOWN
    consecutive_frames: int = 0
    stable: Gesture = Gesture.UNKNOWN


class GestureStabilizer:
    """Require consecutive matching frames before publishing a gesture.

    State is maintained independently for Left and Right hands. A hand that
    disappears is removed immediately, so stale gestures cannot persist.
    """

    def __init__(self, required_frames: int = 4):
        if not isinstance(required_frames, int) or required_frames < 1:
            raise ValueError("required_frames must be a positive integer.")
        self.required_frames = required_frames
        self._states: dict[str, _HandState] = {}

    def reset(self):
        """Clear all per-hand temporal state."""
        self._states.clear()

    def update(self, detections: list[GestureDetection]) -> list[GestureDetection]:
        """Return detections with unconfirmed gestures masked as UNKNOWN."""
        current_sides = {
            detection.handedness
            for detection in detections
            if detection.handedness in {"Left", "Right"}
        }
        for side in list(self._states):
            if side not in current_sides:
                del self._states[side]

        output = []
        for detection in detections:
            side = detection.handedness
            if side not in {"Left", "Right"}:
                output.append(
                    GestureDetection(
                        Gesture.UNKNOWN, side, 0.0, detection.details
                    )
                )
                continue

            state = self._states.setdefault(side, _HandState())
            if detection.gesture is state.candidate:
                state.consecutive_frames += 1
            else:
                state.candidate = detection.gesture
                state.consecutive_frames = 1

            if state.consecutive_frames >= self.required_frames:
                state.stable = state.candidate

            if state.stable is detection.gesture:
                output.append(detection)
            else:
                output.append(
                    GestureDetection(
                        Gesture.UNKNOWN, side, 0.0, detection.details
                    )
                )
        return output
