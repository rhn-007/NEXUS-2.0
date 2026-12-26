"""Camera-free recognition pipeline: one MediaPipe result in, one frame out."""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

from . import config
from .activation import ActivationStatus, GestureActivation
from .gesture_recognizer import Gesture, GestureDetection, GestureRecognizer
from .landmarks import HandLandmarks
from .motion_recognizer import SwipeDirection, SwipeRecognizer
from .runtime import (
    GestureStabilizer, HandednessStabilizer, hand_size, hands_from_result,
)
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
    diamond_points: tuple[tuple[float, float], ...] = ()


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
            hold_seconds=config.ACTIVATION_HOLD_SECONDS,
            max_frame_gap=config.ACTIVATION_MAX_FRAME_GAP
        )
        self.handedness = HandednessStabilizer(
            config.HANDEDNESS_SWITCH_FRAMES, config.TRACK_MATCH_DISTANCE,
            memory_frames=config.TRACK_MEMORY_FRAMES,
        )
        self.swipes = SwipeRecognizer(
            min_displacement=0.24,
            min_duration=0.12,
            dominance_ratio=1.8,
            cooldown=0.8,
            max_sample_gap=config.SWIPE_MAX_SAMPLE_GAP,
            min_straightness=0.88,
            settle_seconds=config.SWIPE_SETTLE_SECONDS,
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

    def _user_x(self, x: float) -> float:
        """The one place camera x becomes the user's own left/right.

        Everything published downstream (pointer, hand positions, palm angle)
        uses this mirror view; nothing else may flip it again.
        """
        return x if self.mirrored else 1.0 - x

    def set_aspect_ratio(self, ratio: float) -> None:
        self.aspect_ratio = float(ratio)
        self.recognizer.aspect_ratio = ratio
        self.swipes.aspect_ratio = ratio
        self.two_hands.aspect_ratio = ratio

    def process(self, result, *, now: float) -> PipelineFrame:
        detected = hands_from_result(result)
        if config.SWAP_HANDS:
            swap = {"Left": "Right", "Right": "Left"}
            detected = [
                replace(h, handedness=swap.get(h.handedness, h.handedness))
                for h in detected
            ]
        hands = self.handedness.update(detected)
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
            # A swipe is only meaningful while this same hand is holding
            # a confirmed open-palm pose. Reset on every other pose so motion
            # during pinching, pointing, or ordinary finger changes cannot
            # leak into a later swipe event.
            if (both_open or seen.gesture is not Gesture.OPEN_PALM
                    or held.gesture is not Gesture.OPEN_PALM):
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
                x = self._user_x(tip.x)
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
        fingertips = {}
        for hand in hands:
            if hand.handedness not in {"Left", "Right"}:
                continue
            indices = (0, 5, 9, 13, 17)
            x = sum(hand.points[i].x for i in indices) / len(indices)
            y = sum(hand.points[i].y for i in indices) / len(indices)
            z = sum(hand.points[i].z for i in indices) / len(indices)
            spatial_positions.append((
                hand.handedness,
                min(1.0, max(0.0, self._user_x(x))),
                min(1.0, max(0.0, y)),
                z,
            ))
            # Keep the four thumb/index tips separate from palm centres. The
            # dispatcher uses these to verify the actual fingertip diamond.
            fingertips[hand.handedness] = tuple(
                (min(1.0, max(0.0, self._user_x(hand.points[index].x))),
                 min(1.0, max(0.0, hand.points[index].y)))
                for index in (4, 8)
            )
            # The cross-palm axis tracks in-plane palm roll more reliably
            # than the wrist-to-middle-finger axis.
            index_mcp, pinky_mcp = hand.points[5], hand.points[17]
            axis_x = (
                self._user_x(pinky_mcp.x) - self._user_x(index_mcp.x)
            ) * self.aspect_ratio
            axis_y = pinky_mcp.y - index_mcp.y
            # A palm turned edge-on has a very short axis whose angle is noise.
            length = math.hypot(axis_x, axis_y)
            if length >= 0.35 * hand_size(hand, self.aspect_ratio):
                hand_angles.append((hand.handedness, math.atan2(axis_y, axis_x)))

        diamond_points = ()
        if set(fingertips) == {"Left", "Right"}:
            diamond_points = (
                fingertips["Left"][0], fingertips["Left"][1],
                fingertips["Right"][1], fingertips["Right"][0],
            )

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
            diamond_points=diamond_points,
        )
