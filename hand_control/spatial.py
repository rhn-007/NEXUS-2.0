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
    """Pinch to move/resize and wrist turns to rotate panels."""

    MIN_PANEL_WIDTH = 0.12
    MIN_PANEL_HEIGHT = 0.10
    MAX_PANEL_WIDTH = 0.70
    MAX_PANEL_HEIGHT = 0.65
    RESIZE_HANDLE_RADIUS = 0.075

    def __init__(
        self, panels=None, *, grab_radius=0.28, smoothing=0.85, mirror_x=True,
        grab_confirm_frames=2, release_confirm_frames=2, tracking_loss_frames=3,
        input_smoothing=1.0, rotation_smoothing=1.0, movement_deadzone=0.0,
    ):
        if not 0.05 <= grab_radius <= 0.5:
            raise ValueError("grab_radius must be between 0.05 and 0.5.")
        if not 0.0 < smoothing <= 1.0:
            raise ValueError("smoothing must be greater than 0 and at most 1.")
        for name, value in (
            ("grab_confirm_frames", grab_confirm_frames),
            ("release_confirm_frames", release_confirm_frames),
            ("tracking_loss_frames", tracking_loss_frames),
        ):
            if not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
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
        self.grab_confirm_frames = grab_confirm_frames
        self.release_confirm_frames = release_confirm_frames
        self.tracking_loss_frames = tracking_loss_frames
        for name, value in (("input_smoothing", input_smoothing), ("rotation_smoothing", rotation_smoothing)):
            if not 0.0 < value <= 1.0:
                raise ValueError(f"{name} must be greater than 0 and at most 1.")
        if not 0.0 <= movement_deadzone <= 0.05:
            raise ValueError("movement_deadzone must be between 0 and 0.05.")
        self.input_smoothing = float(input_smoothing)
        self.rotation_smoothing = float(rotation_smoothing)
        self.movement_deadzone = float(movement_deadzone)
        self._held_by = {}
        self._held_modes = {}
        self._hand_positions = {}
        self._filtered_positions = {}
        self._filtered_angles = {}
        self._active = False
        self._grab_counts = {}
        self._release_counts = {}
        self._missing_counts = {}
        self._resize_origins = {}
        self._rotation_origins = {}
        self.last_event = None

    @property
    def held_objects(self):
        return dict(self._held_by)

    @staticmethod
    def _clamp_panel_center(panel):
        cos_r, sin_r = math.cos(panel.rotation), math.sin(panel.rotation)
        half_x = abs(cos_r) * panel.width / 2 + abs(sin_r) * panel.height / 2
        half_y = abs(sin_r) * panel.width / 2 + abs(cos_r) * panel.height / 2
        panel.x = min(1.0 - half_x, max(half_x, panel.x))
        panel.y = min(1.0 - half_y, max(half_y, panel.y))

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
            if self.mirror_x:
                x = 1.0 - x
            hands[side] = (x, y, z)

        filtered_hands = {}
        for side, position in hands.items():
            previous = self._filtered_positions.get(side)
            if previous is None:
                filtered = position
            else:
                alpha = self.input_smoothing
                filtered = tuple(
                    old + alpha * (new - old) for old, new in zip(previous, position)
                )
                if math.hypot(filtered[0] - previous[0], filtered[1] - previous[1]) < self.movement_deadzone:
                    filtered = (previous[0], previous[1], filtered[2])
            filtered_hands[side] = filtered
        self._filtered_positions = filtered_hands
        self._hand_positions = dict(filtered_hands)

        raw_angles = {
            side: float(angle) for side, angle in getattr(snapshot, "hand_angles", ())
            if side in {"Left", "Right"} and math.isfinite(float(angle))
        }
        filtered_angles = {}
        for side, angle in raw_angles.items():
            previous = self._filtered_angles.get(side)
            if previous is None:
                filtered = angle
            else:
                delta = math.atan2(math.sin(angle - previous), math.cos(angle - previous))
                filtered = math.atan2(
                    math.sin(previous + self.rotation_smoothing * delta),
                    math.cos(previous + self.rotation_smoothing * delta),
                )
            filtered_angles[side] = filtered
        self._filtered_angles = filtered_angles
        hand_angles = filtered_angles
        self._active = bool(snapshot.activation.active)
        if not self._active:
            self._release_held()
            self._grab_counts.clear()
            return self.state()

        gestures = {
            item.handedness: item.gesture.value
            for item in snapshot.detections
            if item.handedness in {"Left", "Right"}
        }

        for side in tuple(self._held_by):
            if side not in hands:
                self._missing_counts[side] = self._missing_counts.get(side, 0) + 1
                if self._missing_counts[side] > self.tracking_loss_frames:
                    self._release_side(side)
                continue

            self._missing_counts[side] = 0
            if gestures.get(side) == "pinch":
                self._release_counts[side] = 0
            else:
                count = self._release_counts.get(side, 0) + 1
                self._release_counts[side] = count
                if count >= self.release_confirm_frames:
                    self._release_side(side)

        occupied = set(self._held_by.values())
        for side in ("Left", "Right"):
            if side not in hands:
                self._grab_counts[side] = 0
                continue
            if side in self._held_by:
                continue
            gesture = gestures.get(side)
            if gesture != "pinch":
                self._grab_counts[side] = 0
                continue

            count = self._grab_counts.get(side, 0) + 1
            self._grab_counts[side] = count
            if count < self.grab_confirm_frames:
                continue

            x, y, _ = filtered_hands[side]
            candidates = []
            for panel_id, panel in self.panels.items():
                if panel_id in occupied:
                    continue
                dx, dy = x - panel.x, y - panel.y
                cos_r, sin_r = math.cos(panel.rotation), math.sin(panel.rotation)
                local_x = cos_r * dx + sin_r * dy
                local_y = -sin_r * dx + cos_r * dy
                handle_x, handle_y = panel.width / 2, panel.height / 2
                handle_distance = math.hypot(handle_x - local_x, handle_y - local_y)
                center_distance = math.hypot(dx, dy)
                if gesture == "pinch" and handle_distance <= self.RESIZE_HANDLE_RADIUS:
                    candidates.append((0, handle_distance, panel_id, "resize"))
                elif center_distance <= self.grab_radius:
                    candidates.append((1, center_distance, panel_id, "move"))
            if not candidates:
                continue
            _, _, panel_id, mode = min(candidates)
            panel = self.panels[panel_id]
            self._held_by[side] = panel_id
            self._held_modes[side] = mode
            occupied.add(panel_id)
            self._release_counts[side] = 0
            self._missing_counts[side] = 0
            if mode == "resize":
                self._resize_origins[side] = (
                    panel.x, panel.y, panel.rotation,
                    panel.width, panel.height,
                )
            elif mode == "move" and side in hand_angles:
                self._rotation_origins[side] = (panel.rotation, hand_angles[side])
            self.last_event = ("grabbed", side, panel_id)

        for side, panel_id in tuple(self._held_by.items()):
            if side not in hands:
                continue
            x, y, _ = filtered_hands[side]
            panel = self.panels[panel_id]
            mode = self._held_modes.get(side)
            if mode == "resize":
                origin_x, origin_y, origin_rotation, origin_width, origin_height = self._resize_origins[side]
                dx, dy = x - origin_x, y - origin_y
                cos_r, sin_r = math.cos(origin_rotation), math.sin(origin_rotation)
                local_x = cos_r * dx + sin_r * dy
                local_y = -sin_r * dx + cos_r * dy
                width = min(self.MAX_PANEL_WIDTH, max(self.MIN_PANEL_WIDTH, local_x + origin_width / 2))
                height = min(self.MAX_PANEL_HEIGHT, max(self.MIN_PANEL_HEIGHT, local_y + origin_height / 2))
                shift_x = (width - origin_width) / 2
                shift_y = (height - origin_height) / 2
                panel.width = width
                panel.height = height
                panel.x = origin_x + cos_r * shift_x - sin_r * shift_y
                panel.y = origin_y + sin_r * shift_x + cos_r * shift_y
            else:
                panel.x += self.smoothing * (x - panel.x)
                panel.y += self.smoothing * (y - panel.y)
                if side in hand_angles and side in self._rotation_origins:
                    start_rotation, start_angle = self._rotation_origins[side]
                    delta = math.atan2(
                        math.sin(hand_angles[side] - start_angle),
                        math.cos(hand_angles[side] - start_angle),
                    )
                    # Ignore tiny natural hand-angle changes; apply deliberate
                    # wrist turns smoothly while the pinch remains held.
                    deadzone = 0.18
                    if abs(delta) > deadzone:
                        adjusted = delta - math.copysign(deadzone, delta)
                        panel.rotation = math.atan2(
                            math.sin(start_rotation + adjusted),
                            math.cos(start_rotation + adjusted),
                        )
            self._clamp_panel_center(panel)

        return self.state()

    def _release_side(self, side):
        panel_id = self._held_by.pop(side, None)
        self._held_modes.pop(side, None)
        self._resize_origins.pop(side, None)
        self._rotation_origins.pop(side, None)
        self._release_counts.pop(side, None)
        self._missing_counts.pop(side, None)
        self._grab_counts[side] = 0
        if panel_id is not None:
            self.last_event = ("released", side, panel_id)

    def _release_held(self):
        for side in tuple(self._held_by):
            self._release_side(side)
        self._held_by.clear()
        self._held_modes.clear()
        self._release_counts.clear()
        self._missing_counts.clear()
        self._resize_origins.clear()
        self._rotation_origins.clear()

    def release_all(self):
        self._release_held()
        self._grab_counts.clear()
        self._hand_positions.clear()
        self._filtered_positions.clear()
        self._filtered_angles.clear()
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
            "held_modes": dict(self._held_modes),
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
