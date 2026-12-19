"""Configuration for the standalone NEXUS hand-tracking subsystem."""

import os
from pathlib import Path

# The model and the hand-control Python environment live outside the repository.
HAND_PYTHON = Path(
    os.environ.get(
        "NEXUS_HAND_PYTHON",
        r"D:\\NEXUS_MODELS\\hand_control\\venv\\Scripts\\python.exe",
    )
)

MODEL_PATH = Path(
    r"D:\NEXUS_MODELS\hand_control\models\hand_landmarker.task"
)

CAMERA_INDEX = 0
FRAME_WIDTH = 640
FRAME_HEIGHT = 480

MAX_HANDS = 2
DETECTION_CONFIDENCE = 0.55
PRESENCE_CONFIDENCE = 0.55
TRACKING_CONFIDENCE = 0.55

WINDOW_NAME = "NEXUS - Hand Tracking Test"
