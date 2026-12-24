"""Camera-relative spatial objects and two-hand manipulation.

This module is independent of Windows input and UI frameworks. It converts
stable hand snapshots into virtual-panel state; it never moves or clicks the
operating-system pointer.
"""
from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass
class SpatialPanel:
    panel_id: str
    x: float
    y: float
    width: float = 0.24
    height: float = 0.18
    rotation: float = 0.0


class SpatialInteractionEngine:
    """Pinch-to-grab virtual panels using normalized camera-relative space."""

    def __init__(self, panels=None, *, grab_radius=0.28, smoothing=0.85, mirror_x=True):
        if not 0.05 <= grab_radius <= 0.5:
            raise ValueError("grab_radius must be between 0.05 and 0.5.")
        if not 0.0 < smoothing <= 1.0:
            raise ValueError("smoothing must be greater than 0 and at most 1.")
        source = list(panels) if panels is not None else [
            SpatialPanel("panel-1", 0.32, 0.46),
            SpatialPanel("panel-2", 0.68, 0.46),
        ]
        self.panels = {panel.panel_id: panel for panel in source}
        if len(self.panels) != len(source):
            raise ValueError("panel IDs must be unique.")
        self.grab_radius = float(grab_radius)
        self.smoothing = float(smoothing)
        self.mirror_x = bool(mirror_x)
        self._held_by = {}
        self._hand_positions = {}
        self._active = False
        self.last_event = None

    @property
    def held_objects(self):
        return dict(self._held_by)

    def update(self, snapshot):
        """Update virtual objects from one HandWorkerSnapshot."""
        self.last_event = None
        if snapshot is None or not snapshot.running or snapshot.error:
            self.release_all()
            return self.state()

        hands = {}
        for side, raw_x, raw_y, raw_z in snapshot.hand_positions:
            x, y, z = float(raw_x), float(raw_y), float(raw_z)
            if (
                side not in {"Left", "Right"}
                or not all(math.isfinite(value) for value in (x, y, z))
                or not 0.0 <= x <= 1.0
                or not 0.0 <= y <= 1.0
            ):
                continue
            # Camera image coordinates run opposite to the user's mirrored
            # workspace view. Keep this transform local to spatial interaction;
            # camera frames and MediaPipe handedness remain untouched.
            if self.mirror_x:
                x = 1.0 - x
            hands[side] = (x, y, z)
        self._hand_positions = {
            side: (x, y, z) for side, (x, y, z) in hands.items()
        }
        self._active = bool(snapshot.activation.active)
        if not self._active:
            self._release_held()
            return self.state()

        gestures = {
            item.handedness: item.gesture.value
            for item in snapshot.detections
            if item.handedness in {"Left", "Right"}
        }

        for side in tuple(self._held_by):
            if side not in hands or gestures.get(side) != "pinch":
                panel_id = self._held_by.pop(side)
                self.last_event = ("released", side, panel_id)

        occupied = set(self._held_by.values())
        for side in ("Left", "Right"):
            if side not in hands or gestures.get(side) != "pinch":
                continue
            x, y, _ = hands[side]
            if side not in self._held_by:
                candidates = [
                    (math.hypot(panel.x - x, panel.y - y), panel_id)
                    for panel_id, panel in self.panels.items()
                    if panel_id not in occupied
                ]
                if not candidates:
                    continue
                distance, panel_id = min(candidates)
                if distance > self.grab_radius:
                    continue
                self._held_by[side] = panel_id
                occupied.add(panel_id)
                self.last_event = ("grabbed", side, panel_id)

            panel = self.panels[self._held_by[side]]
            panel.x += self.smoothing * (x - panel.x)
            panel.y += self.smoothing * (y - panel.y)
            panel.x = min(1.0, max(0.0, panel.x))
            panel.y = min(1.0, max(0.0, panel.y))
        return self.state()

    def _release_held(self):
        if self._held_by:
            side, panel_id = next(iter(self._held_by.items()))
            self.last_event = ("released", side, panel_id)
        self._held_by.clear()

    def release_all(self):
        self._release_held()
        self._hand_positions.clear()
        self._active = False

    def state(self):
        return {
            "panels": tuple(
                {
                    "id": panel.panel_id, "x": panel.x, "y": panel.y,
                    "width": panel.width, "height": panel.height,
                    "rotation": panel.rotation,
                }
                for panel in self.panels.values()
            ),
            "held_by": dict(self._held_by),
            "hands": dict(self._hand_positions),
            "active": self._active,
            "last_event": self.last_event,
        }


class SpatialInteractionController:
    """Service-compatible spatial controller with no desktop-input surface."""

    def __init__(self, engine=None):
        self.engine = engine or SpatialInteractionEngine()
        self.last_state = self.engine.state()

    def start(self):
        self.engine = SpatialInteractionEngine()
        self.last_state = self.engine.state()

    def update(self, snapshot):
        self.last_state = self.engine.update(snapshot)

    def stop(self, timeout=2.0):
        self.engine.release_all()
        self.last_state = self.engine.state()
        return True
