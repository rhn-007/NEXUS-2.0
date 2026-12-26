"""Conversion and temporal stabilization for live hand gestures.

This layer is deliberately side-effect free: it converts MediaPipe results and
stabilizes labels, but never sends keyboard, mouse, or desktop commands.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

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
            score = min(1.0, max(0.0, float(getattr(category, "score", 0.0) or 0.0)))

        hands.append(
            HandLandmarks.from_mediapipe(
                landmarks, handedness=side, score=score
            )
        )
    return hands


def palm_center(hand: HandLandmarks) -> tuple[float, float]:
    """Mean of the wrist and knuckles; stable under finger movement."""
    points = [hand.points[index] for index in (0, 5, 9, 13, 17)]
    return (
        sum(point.x for point in points) / len(points),
        sum(point.y for point in points) / len(points),
    )


def hand_size(hand: HandLandmarks, aspect_ratio: float = 1.0) -> float:
    """Apparent palm length in frame-height units (a camera-distance proxy)."""
    wrist, knuckle = hand.points[0], hand.points[9]
    return math.hypot((knuckle.x - wrist.x) * aspect_ratio, knuckle.y - wrist.y)


@dataclass
class _Track:
    center: tuple[float, float]
    side: str
    contrary: int = 0
    missed: int = 0


class HandednessStabilizer:
    """Keep Left/Right labels consistent across frames.

    Hands are matched by position. A tracked hand changes side only after
    ``switch_frames`` contrary frames, two hands never share a label, and a
    second detection of the same physical hand is dropped. A hand that is not
    seen is remembered for ``memory_frames`` frames, so it keeps its label
    through a brief dropout.
    """

    def __init__(self, switch_frames: int = 5, match_distance: float = 0.25,
                 memory_frames: int = 0):
        if switch_frames < 1 or match_distance <= 0:
            raise ValueError("switch_frames and match_distance must be positive.")
        self.switch_frames = int(switch_frames)
        self.match_distance = float(match_distance)
        self.memory_frames = int(memory_frames)
        self._tracks: list[_Track] = []

    def reset(self) -> None:
        self._tracks = []

    def _dedupe(self, hands):
        kept: list[HandLandmarks] = []
        for hand in hands:
            twin = next(
                (i for i, other in enumerate(kept)
                 if math.dist(palm_center(hand), palm_center(other))
                 < 0.4 * min(hand_size(hand), hand_size(other))),
                None,
            )
            if twin is None:
                kept.append(hand)
            elif hand.handedness_score > kept[twin].handedness_score:
                kept[twin] = hand
        return kept

    def update(self, hands: list[HandLandmarks]) -> list[HandLandmarks]:
        hands = self._dedupe(hands)
        pairs = sorted(
            (math.dist(palm_center(hand), track.center), h, t)
            for h, hand in enumerate(hands)
            for t, track in enumerate(self._tracks)
        )
        matched: dict[int, _Track] = {}
        used: set[int] = set()
        for distance, h, t in pairs:
            if distance <= self.match_distance and h not in matched and t not in used:
                matched[h] = self._tracks[t]
                used.add(t)

        tracks, tracks_to_keep = [], []
        for index, hand in enumerate(hands):
            track = matched.get(index)
            center = palm_center(hand)
            if track is None:
                track = _Track(center, hand.handedness)
            else:
                track.center, track.missed = center, 0
                if hand.handedness == track.side or hand.handedness == "Unknown":
                    track.contrary = 0
                else:
                    track.contrary += 1
                    if track.side == "Unknown" or track.contrary >= self.switch_frames:
                        track.side, track.contrary = hand.handedness, 0
            tracks.append(track)

        if len(tracks) == 2 and tracks[0].side == tracks[1].side != "Unknown":
            # Keep the established (matched), then higher-scoring, hand.
            keeper = max(
                range(2),
                key=lambda i: (i in matched, hands[i].handedness_score),
            )
            other = tracks[1 - keeper]
            other.side = "Left" if tracks[keeper].side == "Right" else "Right"
            other.contrary = 0

        for index, old in enumerate(self._tracks):
            replaced = any(math.dist(old.center, new.center) <= self.match_distance
                           for new in tracks)
            if index not in used and not replaced and old.missed < self.memory_frames:
                old.missed += 1
                tracks_to_keep.append(old)
        self._tracks = tracks + tracks_to_keep
        return [
            replace(hand, handedness=track.side)
            for hand, track in zip(hands, tracks)
        ]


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
    contrary_frames: int = 0
    published: GestureDetection | None = None


class GestureStabilizer:
    """Require consecutive matching frames before publishing a gesture.

    State is maintained independently for Left and Right hands. A hand that
    disappears is removed immediately, so stale gestures cannot persist.
    """

    def __init__(self, required_frames: int = 4, release_frames: int = 1):
        if not isinstance(required_frames, int) or required_frames < 1:
            raise ValueError("required_frames must be a positive integer.")
        if not isinstance(release_frames, int) or release_frames < 1:
            raise ValueError("release_frames must be a positive integer.")
        self.required_frames = required_frames
        # A confirmed gesture survives release_frames - 1 noisy frames.
        self.release_frames = release_frames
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
                state.contrary_frames = 0
                state.published = detection
                output.append(detection)
                continue
            state.contrary_frames += 1
            if state.published is not None and state.contrary_frames < self.release_frames:
                output.append(state.published)
            else:
                state.stable = Gesture.UNKNOWN
                state.published = None
                output.append(
                    GestureDetection(
                        Gesture.UNKNOWN, side, 0.0, detection.details
                    )
                )
        return output
