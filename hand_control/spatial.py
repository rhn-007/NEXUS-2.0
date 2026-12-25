"""Virtual NEXUS panels: geometry, stacking order and manipulation.

Panel positions and sizes are fractions of the screen. Rotation is a real
on-screen angle (radians, clockwise), so hit testing uses the screen's aspect
ratio. Gesture handling and ownership live in dispatcher.py.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math


@dataclass
class SpatialPanel:
    panel_id: str
    x: float
    y: float
    width: float = 0.24
    height: float = 0.18
    rotation: float = 0.0
    visible: bool = True


class PanelScene:
    MIN_WIDTH, MIN_HEIGHT = 0.12, 0.10
    MAX_WIDTH, MAX_HEIGHT = 0.70, 0.65
    HANDLE_RADIUS = 0.04  # fraction of screen height

    def __init__(self, panels=None, *, aspect: float = 16 / 9):
        source = list(panels) if panels is not None else [
            SpatialPanel("panel-1", 0.32, 0.46), SpatialPanel("panel-2", 0.68, 0.46),
        ]
        self.panels = {panel.panel_id: panel for panel in source}
        if len(self.panels) != len(source):
            raise ValueError("panel IDs must be unique.")
        self.order = [panel.panel_id for panel in source]  # last is on top
        self.aspect = float(aspect)

    def _local(self, panel, x, y):
        """Point relative to the panel centre, unrotated, in screen heights."""
        dx, dy = (x - panel.x) * self.aspect, y - panel.y
        c, s = math.cos(panel.rotation), math.sin(panel.rotation)
        return c * dx + s * dy, -s * dx + c * dy

    def hit_test(self, x, y):
        """Return (panel_id, "move"|"resize") for the topmost panel hit, or None."""
        for panel_id in reversed(self.order):
            panel = self.panels[panel_id]
            if not panel.visible:
                continue
            local_x, local_y = self._local(panel, x, y)
            half_w, half_h = panel.width * self.aspect / 2, panel.height / 2
            if math.hypot(local_x - half_w, local_y - half_h) <= self.HANDLE_RADIUS:
                return panel_id, "resize"
            if abs(local_x) <= half_w and abs(local_y) <= half_h:
                return panel_id, "move"
        return None

    def raise_panel(self, panel_id):
        self.order.remove(panel_id)
        self.order.append(panel_id)

    def remove(self, panel_id):
        if self.panels.pop(panel_id, None) is not None:
            self.order.remove(panel_id)

    def clamp(self, panel):
        c, s = abs(math.cos(panel.rotation)), abs(math.sin(panel.rotation))
        width = panel.width * self.aspect
        half_x = min(0.5, (c * width + s * panel.height) / 2 / self.aspect)
        half_y = min(0.5, (s * width + c * panel.height) / 2)
        panel.x = min(1.0 - half_x, max(half_x, panel.x))
        panel.y = min(1.0 - half_y, max(half_y, panel.y))

    def resize(self, panel, start: SpatialPanel, dx, dy):
        """Drag the lower-right corner by (dx, dy); the upper-left stays put."""
        c, s = math.cos(start.rotation), math.sin(start.rotation)
        dx *= self.aspect
        local_x, local_y = c * dx + s * dy, -s * dx + c * dy
        panel.width = min(self.MAX_WIDTH, max(self.MIN_WIDTH, start.width + local_x / self.aspect))
        panel.height = min(self.MAX_HEIGHT, max(self.MIN_HEIGHT, start.height + local_y))
        shift_x = (panel.width - start.width) * self.aspect / 2
        shift_y = (panel.height - start.height) / 2
        panel.x = start.x + (c * shift_x - s * shift_y) / self.aspect
        panel.y = start.y + s * shift_x + c * shift_y
        self.clamp(panel)

    def snapshot(self):
        """Visible panels, bottom first, as plain dicts."""
        result = []
        for panel_id in self.order:
            data = asdict(self.panels[panel_id])
            data["id"] = data.pop("panel_id")
            if data["visible"]:
                result.append(data)
        return tuple(result)
