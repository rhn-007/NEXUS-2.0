"""Persistent, validated user settings for hand control."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import json
import math
import os
from pathlib import Path

SETTINGS_PATH = Path(os.environ.get("APPDATA", str(Path.home()))) / "NEXUS" / "hand_settings.json"

# Poses that may be assigned to right-click and scrolling. Pinch, open palm,
# fist and the two-finger cursor pose have fixed meanings.
ASSIGNABLE_GESTURES = ("point", "three_fingers", "four_fingers", "peace", "thumbs_up", "thumbs_down")


@dataclass
class HandSettings:
    # camera and tracking (applied when tracking restarts)
    camera_index: int = 0
    tracking_confidence: float = 0.45
    mirror_frames: bool = False
    swap_hands: bool = False
    activation_seconds: float = 5.0
    # feature switches
    windows_enabled: bool = True
    nexus_enabled: bool = True
    window_swipes: bool = True
    confirm_sensitive_clicks: bool = True
    all_monitors: bool = True
    # movement
    cursor_sensitivity: float = 1.0
    movement_smoothing: float = 0.5
    movement_deadzone: float = 0.002
    rotation_smoothing: float = 0.6
    rotation_sensitivity: float = 1.0
    rotation_deadzone_degrees: float = 8.0
    scroll_sensitivity: float = 1.0
    scroll_natural: bool = True
    drag_threshold: float = 0.015
    # timing
    grab_confirm_frames: int = 2
    release_confirm_frames: int = 2
    tracking_grace_frames: int = 8
    hold_seconds: float = 0.8
    right_click_seconds: float = 0.5
    right_click_gesture: str = "three_fingers"
    scroll_gesture: str = "point"
    # calibration: the part of the camera view mapped to the whole screen
    left: float = 0.15
    right: float = 0.85
    top: float = 0.15
    bottom: float = 0.85

    LIMITS = {
        "camera_index": (0, 10), "tracking_confidence": (0.2, 0.9),
        "activation_seconds": (0.5, 5.0), "cursor_sensitivity": (0.5, 3.0),
        "movement_smoothing": (0.0, 1.0), "movement_deadzone": (0.0, 0.02),
        "rotation_smoothing": (0.0, 1.0), "rotation_sensitivity": (0.25, 3.0),
        "rotation_deadzone_degrees": (0.0, 30.0), "scroll_sensitivity": (0.25, 4.0),
        "drag_threshold": (0.005, 0.08), "grab_confirm_frames": (1, 6),
        "release_confirm_frames": (1, 6), "tracking_grace_frames": (0, 30),
        "hold_seconds": (0.3, 3.0), "right_click_seconds": (0.2, 2.0),
        "left": (0.0, 1.0), "right": (0.0, 1.0), "top": (0.0, 1.0), "bottom": (0.0, 1.0),
    }

    def validated(self) -> "HandSettings":
        """Return a copy with every value forced into its safe range."""
        defaults, clean = HandSettings(), {}
        for item in fields(self):
            value, default = getattr(self, item.name), getattr(defaults, item.name)
            if isinstance(default, bool):
                value = value if isinstance(value, bool) else default
            elif isinstance(default, str):
                value = value if value in ASSIGNABLE_GESTURES else default
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    value = default
                low, high = self.LIMITS[item.name]
                value = type(default)(min(high, max(low, value)))
            clean[item.name] = value
        if clean["right"] - clean["left"] < 0.15:
            clean["left"], clean["right"] = defaults.left, defaults.right
        if clean["bottom"] - clean["top"] < 0.15:
            clean["top"], clean["bottom"] = defaults.top, defaults.bottom
        if clean["right_click_gesture"] == clean["scroll_gesture"]:
            clean["right_click_gesture"] = defaults.right_click_gesture
            clean["scroll_gesture"] = defaults.scroll_gesture
        return HandSettings(**clean)

    def worker_environment(self) -> dict:
        """Settings the camera subprocess reads through config.py."""
        return {
            "NEXUS_HAND_CAMERA": str(self.camera_index),
            "NEXUS_HAND_CONFIDENCE": str(self.tracking_confidence),
            "NEXUS_HAND_MIRROR": "1" if self.mirror_frames else "0",
            "NEXUS_HAND_SWAP": "1" if self.swap_hands else "0",
            "NEXUS_HAND_ACTIVATION_SECONDS": str(self.activation_seconds),
        }


def load_settings(path=SETTINGS_PATH) -> HandSettings:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        # The former default was two seconds; preserve the user's requested
        # five-second deliberate activation hold when migrating old settings.
        if data.get("activation_seconds") == 2.0:
            data["activation_seconds"] = 5.0
        # Migrate the former default scroll pose to one-finger pointing.
        if data.get("scroll_gesture") == "peace":
            data["scroll_gesture"] = "point"
        known = {item.name for item in fields(HandSettings)}
        return HandSettings(**{k: v for k, v in data.items() if k in known}).validated()
    except (OSError, ValueError, TypeError, AttributeError):
        return HandSettings()


def save_settings(settings: HandSettings, path=SETTINGS_PATH) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(settings.validated()), indent=2), encoding="utf-8")
    os.replace(temporary, path)
