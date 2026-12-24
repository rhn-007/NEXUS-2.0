"""Serializable, dependency-light hand-worker snapshot protocol."""

from __future__ import annotations

from dataclasses import dataclass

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
    motion_events: tuple[str, ...] = ()
    two_hand_events: tuple[str, ...] = ()
    # Frame counter from one worker run. Events belong to exactly one sequence
    # number; 0 means the sender did not provide one.
    sequence: int = 0


def snapshot_to_payload(snapshot: HandWorkerSnapshot) -> dict:
    """Convert a snapshot to JSON-compatible primitive values."""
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
        "motion_events": snapshot.motion_events,
        "two_hand_events": snapshot.two_hand_events,
        "sequence": snapshot.sequence,
    }


def _gesture(value) -> Gesture:
    try:
        return Gesture(value)
    except ValueError:
        return Gesture.UNKNOWN


def snapshot_from_payload(payload: dict) -> HandWorkerSnapshot:
    """Validate and reconstruct a worker snapshot received over IPC."""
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

    return HandWorkerSnapshot(
        detections=detections,
        activation=activation,
        fps=float(payload.get("fps", 0.0)),
        hands_detected=int(payload.get("hands_detected", len(detections))),
        running=bool(payload.get("running", False)),
        error=payload.get("error"),
        pointer_position=position,
        pointer_handedness=pointer_handedness,
        motion_events=tuple(str(item) for item in payload.get("motion_events") or ()),
        two_hand_events=tuple(str(item) for item in payload.get("two_hand_events") or ()),
        sequence=int(payload.get("sequence") or 0),
    )
