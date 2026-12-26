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
    os.environ.get(
        "NEXUS_HAND_MODEL",
        r"D:\NEXUS_MODELS\hand_control\models\hand_landmarker.task",
    )
)


def _env_number(name, default, low, high):
    try:
        return type(default)(min(high, max(low, float(os.environ.get(name, default)))))
    except ValueError:
        return default


CAMERA_INDEX = _env_number("NEXUS_HAND_CAMERA", 0, 0, 10)
FRAME_WIDTH = 640
FRAME_HEIGHT = 480

MAX_HANDS = 2
_CONFIDENCE = _env_number("NEXUS_HAND_CONFIDENCE", 0.45, 0.2, 0.9)
DETECTION_CONFIDENCE = _CONFIDENCE
PRESENCE_CONFIDENCE = _CONFIDENCE
TRACKING_CONFIDENCE = _CONFIDENCE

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

# Set NEXUS_HAND_MIRROR=1 to flip camera frames before detection. MediaPipe
# labels handedness as if the image were a mirror view; if your right hand is
# reported as "Left" (and left/right motion feels reversed), turn this on.
MIRROR_FRAMES = os.environ.get("NEXUS_HAND_MIRROR", "0") == "1"

# Set NEXUS_HAND_SWAP=1 if left and right hands are reported the wrong way round.
SWAP_HANDS = os.environ.get("NEXUS_HAND_SWAP", "0") == "1"
ACTIVATION_HOLD_SECONDS = _env_number("NEXUS_HAND_ACTIVATION_SECONDS", 2.0, 0.5, 5.0)

# Temporal filtering.
GESTURE_CONFIRM_FRAMES = 2       # matching frames before a gesture is published
GESTURE_RELEASE_FRAMES = 3       # the 3rd contrary frame drops the old gesture
HANDEDNESS_SWITCH_FRAMES = 5     # contrary frames before a hand changes side
TRACK_MATCH_DISTANCE = 0.25      # max normalized palm movement between frames
TRACK_MEMORY_FRAMES = 6          # frames a vanished hand keeps its left/right label
ACTIVATION_MAX_FRAME_GAP = 0.5   # a longer stall restarts the 2 s hold
SWIPE_SETTLE_SECONDS = 0.25      # ignore motion while a hand is entering view
SWIPE_MAX_SAMPLE_GAP = 0.25
MAX_CAMERA_READ_FAILURES = 15
CAMERA_RETRY_SECONDS = 0.05
CAMERA_REOPEN_SECONDS = 1.0   # pause between attempts to reopen a lost camera
