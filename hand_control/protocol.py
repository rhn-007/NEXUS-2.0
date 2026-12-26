"""Serializable, dependency-light hand-worker snapshot protocol."""

from __future__ import annotations

from dataclasses import dataclass
import math

from .activation import ActivationStatus
from .gesture_recognizer import Gesture, GestureDetection


@dataclass(frozen=True)
class HandWorkerSnapshot:
    """Latest thread-safe state published by the hand worker."""

    detections: tuple[GestureDetection, ...]
    activation: ActivationStatus
    fps: float
    hands_detected: int
    running: bool
    error: str | None = None
    pointer_position: tuple[float, float] | None = None
    pointer_handedness: str | None = None
    hand_positions: tuple[tuple[str, float, float, float], ...] = ()
    motion_events: tuple[str, ...] = ()
    two_hand_events: tuple[str, ...] = ()
    sequence: int = 0
    hand_angles: tuple[tuple[str, float], ...] = ()
    timestamp: float | None = None     # when the camera frame was captured
    diamond_points: tuple[tuple[float, float], ...] = ()     # when the camera frame was captured


def snapshot_to_payload(snapshot: HandWorkerSnapshot) -> dict:
    return {
        "detections": [
            {
                "gesture": item.gesture.value,
                "handedness": item.handedness,
                "confidence": item.confidence,
                "details": dict(item.details),
            }
            for item in snapshot.detections
        ],
        "activation": {
            "active": snapshot.activation.active,
            "prompt": snapshot.activation.prompt,
            "hold_progress": snapshot.activation.hold_progress,
            "event": snapshot.activation.event,
        },
        "fps": snapshot.fps,
        "hands_detected": snapshot.hands_detected,
        "running": snapshot.running,
        "error": snapshot.error,
        "pointer_position": snapshot.pointer_position,
        "pointer_handedness": snapshot.pointer_handedness,
        "hand_positions": snapshot.hand_positions,
        "hand_angles": snapshot.hand_angles,
        "diamond_points": snapshot.diamond_points,
        "motion_events": snapshot.motion_events,
        "two_hand_events": snapshot.two_hand_events,
        "sequence": snapshot.sequence,
        "timestamp": snapshot.timestamp,
    }


def _gesture(value) -> Gesture:
    try:
        return Gesture(value)
    except ValueError:
        return Gesture.UNKNOWN


def snapshot_from_payload(payload: dict) -> HandWorkerSnapshot:
    activation_data = payload.get("activation") or {}
    activation = ActivationStatus(
        active=bool(activation_data.get("active", False)),
        prompt=str(activation_data.get("prompt", "HAND CONTROL DISABLED")),
        hold_progress=float(activation_data.get("hold_progress", 0.0)),
        event=activation_data.get("event"),
    )
    detections = tuple(
        GestureDetection(
            gesture=_gesture(item.get("gesture", Gesture.UNKNOWN.value)),
            handedness=str(item.get("handedness", "Unknown")),
            confidence=float(item.get("confidence", 0.0)),
            details={
                str(key): bool(value)
                for key, value in (item.get("details") or {}).items()
            },
        )
        for item in (payload.get("detections") or ())
    )
    position = payload.get("pointer_position")
    if position is not None:
        if len(position) != 2:
            raise ValueError("pointer_position must contain exactly two values.")
        position = (float(position[0]), float(position[1]))
        if not all(0.0 <= value <= 1.0 for value in position):
            raise ValueError("pointer_position values must be normalized to 0..1.")

    pointer_handedness = payload.get("pointer_handedness")
    if pointer_handedness not in {None, "Left", "Right"}:
        raise ValueError("pointer_handedness must be Left, Right or null.")
    if position is None:
        pointer_handedness = None

    hand_positions = []
    for item in payload.get("hand_positions") or ():
        if len(item) != 4 or item[0] not in {"Left", "Right"}:
            raise ValueError("Each hand position must be (Left|Right, x, y, z).")
        values = tuple(float(value) for value in item[1:])
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Hand positions must contain finite coordinates.")
        if not 0.0 <= values[0] <= 1.0 or not 0.0 <= values[1] <= 1.0:
            raise ValueError("Hand x/y positions must be normalized to 0..1.")
        hand_positions.append((item[0], *values))

    diamond_points = []
    for point in payload.get("diamond_points") or ():
        if len(point) != 2:
            raise ValueError("Each diamond point must contain x and y.")
        x, y = float(point[0]), float(point[1])
        if not math.isfinite(x) or not math.isfinite(y) or not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError("Diamond points must be finite and normalized to 0..1.")
        diamond_points.append((x, y))
    if diamond_points and len(diamond_points) != 4:
        raise ValueError("diamond_points must contain exactly four fingertips.")

    timestamp = payload.get("timestamp")
    if timestamp is not None:
        timestamp = float(timestamp)
        if not math.isfinite(timestamp):
            timestamp = None

    return HandWorkerSnapshot(
        timestamp=timestamp,
        detections=detections,
        activation=activation,
        fps=float(payload.get("fps", 0.0)),
        hands_detected=int(payload.get("hands_detected", len(detections))),
        running=bool(payload.get("running", False)),
        error=payload.get("error"),
        pointer_position=position,
        pointer_handedness=pointer_handedness,
        hand_positions=tuple(hand_positions),
        hand_angles=tuple(
            (str(item[0]), float(item[1]))
            for item in payload.get("hand_angles") or ()
            if len(item) == 2 and item[0] in {"Left", "Right"}
            and math.isfinite(float(item[1]))
        ),
        motion_events=tuple(str(item) for item in payload.get("motion_events") or ()),
        two_hand_events=tuple(str(item) for item in payload.get("two_hand_events") or ()),
        sequence=int(payload.get("sequence") or 0),
        diamond_points=tuple(diamond_points),
    )
