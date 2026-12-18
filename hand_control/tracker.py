"""MediaPipe Tasks-based two-hand landmark tracker."""

from pathlib import Path
import time

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

from . import config


class HandTracker:
    """Detect up to two hands in sequential BGR OpenCV frames."""

    def __init__(self, model_path=None):
        self.model_path = Path(model_path or config.MODEL_PATH)
        if not self.model_path.is_file():
            raise FileNotFoundError(
                f"Hand tracking model not found: {self.model_path}"
            )

        self._last_timestamp_ms = -1
        self._start_time = time.perf_counter()
        self._closed = False

        options = vision.HandLandmarkerOptions(
            base_options=mp_python.BaseOptions(
                model_asset_path=str(self.model_path)
            ),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=config.MAX_HANDS,
            min_hand_detection_confidence=config.DETECTION_CONFIDENCE,
            min_hand_presence_confidence=config.PRESENCE_CONFIDENCE,
            min_tracking_confidence=config.TRACKING_CONFIDENCE,
        )
        self._landmarker = vision.HandLandmarker.create_from_options(options)

    def detect(self, frame):
        """Return a MediaPipe HandLandmarkerResult for a BGR frame."""
        if self._closed:
            raise RuntimeError("HandTracker is closed.")
        if frame is None or getattr(frame, "size", 0) == 0:
            raise ValueError("Input frame is empty.")

        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        rgb_frame = rgb_frame.copy()
        mp_image = mp.Image(
            image_format=mp.ImageFormat.SRGB,
            data=rgb_frame,
        )

        timestamp_ms = int(
            (time.perf_counter() - self._start_time) * 1000
        )
        timestamp_ms = max(timestamp_ms, self._last_timestamp_ms + 1)
        self._last_timestamp_ms = timestamp_ms

        return self._landmarker.detect_for_video(mp_image, timestamp_ms)

    def close(self):
        """Release MediaPipe resources; safe to call more than once."""
        if not self._closed:
            self._landmarker.close()
            self._closed = True
