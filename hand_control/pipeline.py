"""Camera-free recognition pipeline: one MediaPipe result in, one frame out."""

from __future__ import annotations

from dataclasses import dataclass
import math

from . import config
from .activation import ActivationStatus, GestureActivation
from .gesture_recognizer import Gesture, GestureDetection, GestureRecognizer
from .landmarks import HandLandmarks
from .motion_recognizer import SwipeDirection, SwipeRecognizer
from .runtime import GestureStabilizer, HandednessStabilizer, hands_from_result
from .two_hand_recognizer import TwoHandRecognizer

_POINTER_GESTURES = frozenset(
    {Gesture.TWO_FINGER_CURSOR, Gesture.PINCH, Gesture.POINT}
)


@dataclass(frozen=True)
class PipelineFrame:
    hands: tuple[HandLandmarks, ...]
    detections: tuple[GestureDetection, ...]
    activation: ActivationStatus
    pointer_position: tuple[float, float] | None
    pointer_handedness: str | None
    motion_events: tuple[str, ...]
    two_hand_events: tuple[str, ...]
    hand_positions: tuple[tuple[str, float, float, float], ...] = ()
    hand_angles: tuple[tuple[str, float], ...] = ()


class HandPipeline:
    """Owns all temporal recognition state. It never touches the desktop."""

    def __init__(
        self, *, recognizer=None, stabilizer=None, activation=None,
        mirrored: bool | None = None,
    ):
        self.mirrored = config.MIRROR_FRAMES if mirrored is None else bool(mirrored)
        self.aspect_ratio = 1.0
        self.recognizer = recognizer or GestureRecognizer()
        self.stabilizer = stabilizer or GestureStabilizer(
            required_frames=config.GESTURE_CONFIRM_FRAMES,
            release_frames=config.GESTURE_RELEASE_FRAMES,
        )
        self.activation = activation or GestureActivation(
            max_frame_gap=config.ACTIVATION_MAX_FRAME_GAP
        )
        self.handedness = HandednessStabilizer(
            config.HANDEDNESS_SWITCH_FRAMES, config.TRACK_MATCH_DISTANCE
        )
        self.swipes = SwipeRecognizer(
            settle_seconds=config.SWIPE_SETTLE_SECONDS,
            max_sample_gap=config.SWIPE_MAX_SAMPLE_GAP,
        )
        self.two_hands = TwoHandRecognizer()
        self._pointers: dict[str, tuple[float, float]] = {}

    def reset(self) -> None:
        self.activation.reset()
        self.stabilizer.reset()
        self.recognizer.reset()
        self.handedness.reset()
        self.swipes.reset()
        self.two_hands.reset()
        self._pointers.clear()

    def _user_direction(self, event: SwipeDirection) -> SwipeDirection:
        if self.mirrored:
            return event
        swapped = {
            SwipeDirection.LEFT: SwipeDirection.RIGHT,
            SwipeDirection.RIGHT: SwipeDirection.LEFT,
        }
        return swapped.get(event, event)

    def set_aspect_ratio(self, ratio: float) -> None:
        self.aspect_ratio = float(ratio)
        self.recognizer.aspect_ratio = ratio
        self.swipes.aspect_ratio = ratio
        self.two_hands.aspect_ratio = ratio

    def process(self, result, *, now: float) -> PipelineFrame:
        hands = self.handedness.update(hands_from_result(result))
        sides = [hand.handedness for hand in hands]
        self.recognizer.reset_missing_hands(sides)
        raw = [self.recognizer.recognize(hand) for hand in hands]
        stable = self.stabilizer.update(raw)
        status = self.activation.update(stable, now=now)

        two_hand_events = self.two_hands.update(hands, stable, now=now)
        both_open = len(stable) == 2 and all(
            item.gesture is Gesture.OPEN_PALM for item in stable
        )

        motion_events = []
        self.swipes.reset_missing_hands(sides)
        for hand, seen, held in zip(hands, raw, stable):
            if both_open or _POINTER_GESTURES & {seen.gesture, held.gesture}:
                self.swipes.reset_hand(hand.handedness)
                continue
            event = self.swipes.update(hand, now=now)
            if event:
                motion_events.append(self._user_direction(event).value)

        candidates = {}
        for hand, seen, held in zip(hands, raw, stable):
            side = held.handedness
            if side not in {"Left", "Right"} or held.gesture not in _POINTER_GESTURES:
                continue
            if seen.gesture is held.gesture or side not in self._pointers:
                tip = hand.points[8]
                x = 1.0 - tip.x if self.mirrored else tip.x
                self._pointers[side] = (
                    min(1.0, max(0.0, x)),
                    min(1.0, max(0.0, tip.y)),
                )
            candidates[side] = self._pointers[side]
        for side in list(self._pointers):
            if side not in candidates:
                del self._pointers[side]
        pointer_side = next(
            (side for side in ("Right", "Left") if side in candidates), None
        )

        spatial_positions = []
        hand_angles = []
        for hand in hands:
            if hand.handedness not in {"Left", "Right"}:
                continue
            indices = (0, 5, 9, 13, 17)
            x = sum(hand.points[i].x for i in indices) / len(indices)
            y = sum(hand.points[i].y for i in indices) / len(indices)
            z = sum(hand.points[i].z for i in indices) / len(indices)
            if self.mirrored:
                x = 1.0 - x
            spatial_positions.append((
                hand.handedness,
                min(1.0, max(0.0, x)),
                min(1.0, max(0.0, y)),
                z,
            ))
            # Palm direction provides a stable roll angle for two-finger rotation.
            wrist, middle_mcp = hand.points[0], hand.points[9]
            hand_angles.append((
                hand.handedness,
                math.atan2(
                    middle_mcp.y - wrist.y,
                    (middle_mcp.x - wrist.x) * self.aspect_ratio * (-1.0 if self.mirrored else 1.0),
                ),
            ))

        return PipelineFrame(
            hands=tuple(hands),
            detections=tuple(stable),
            activation=status,
            pointer_position=candidates.get(pointer_side),
            pointer_handedness=pointer_side,
            motion_events=tuple(motion_events),
            two_hand_events=two_hand_events,
            hand_positions=tuple(spatial_positions),
            hand_angles=tuple(hand_angles),
        )
