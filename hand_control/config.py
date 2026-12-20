"""Configuration for the standalone NEXUS hand-tracking subsystem."""

import os
from pathlib import Path

# The model and the hand-control Python environment live outside the repository.
HAND_PYTHON = Path(
    os.environ.get(
        "NEXUS_HAND_PYTHON",
        r"D:\NEXUS_MODELS\hand_control\venv\Scripts\python.exe",
    )
)

MODEL_PATH = Path(
    r"D:\NEXUS_MODELS\hand_control\models\hand_landmarker.task"
)

CAMERA_INDEX = 0
FRAME_WIDTH = 640
FRAME_HEIGHT = 480

MAX_HANDS = 2
DETECTION_CONFIDENCE = 0.45
PRESENCE_CONFIDENCE = 0.45
TRACKING_CONFIDENCE = 0.45

WINDOW_NAME = "NEXUS - Hand Tracking Test"

# Comfortable camera-space region mapped to the complete desktop. Adjust these
# four normalized values after testing your camera framing.
CURSOR_CALIBRATION_LEFT = 0.10
CURSOR_CALIBRATION_RIGHT = 0.90
CURSOR_CALIBRATION_TOP = 0.10
CURSOR_CALIBRATION_BOTTOM = 0.90

# User-created movement gestures are stored outside the repository so they
# persist across updates and are not committed to Git.
GESTURE_LIBRARY_PATH = (
    Path(os.environ.get("APPDATA", str(Path.home())))
    / "NEXUS"
    / "hand_gestures.json"
)
